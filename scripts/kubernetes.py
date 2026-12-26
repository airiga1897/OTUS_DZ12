"""Configure Kubernetes, install the portal and verify the cluster backup."""

from contextlib import closing
import hashlib
import json
from pathlib import Path, PurePosixPath
import ssl
import tarfile
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, HTTPSHandler, build_opener

from portal import verify_portal

ROOT = Path(__file__).resolve().parents[1]
EDGE = "dz12-edge"
WORKER = "dz12-web"
NODE_IPS = {EDGE: "10.82.2.10", WORKER: "10.82.1.11"}
FLANNEL = "https://github.com/flannel-io/flannel/releases/download/v0.27.4/kube-flannel.yml"


def verify_backup(path):
    with tarfile.open(path, "r:gz") as archive:
        required = ("etcd.db", "status.json", "portal.yaml", "volumes.yaml",
                    "kubernetes/pki/ca.crt", "kubernetes/manifests/etcd.yaml")
        if any(not archive.getmember(name).isfile() or not archive.getmember(name).size
               for name in required):
            raise RuntimeError("В резервной копии отсутствуют обязательные файлы")
        with closing(archive.extractfile("status.json")) as report:
            status = json.load(report)
        if int(status.get("revision", 0)) <= 0:
            raise RuntimeError("etcdutl не подтвердил содержимое снимка")


def stage_restore(source, destination):
    verify_backup(source)
    required = {"etcd.db", "status.json", "kubernetes/manifests/etcd.yaml",
                "kubernetes/pki/ca.crt", "kubernetes/pki/ca.key"}
    files = set()
    with tarfile.open(source, "r:gz") as saved, tarfile.open(destination, "w:gz") as staged:
        for member in saved:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or "\\" in member.name:
                raise RuntimeError("Недопустимый путь в архиве")
            if member.name not in required and path.parts[:2] != ("kubernetes", "pki"):
                continue
            if member.isdir():
                continue
            if not member.isfile() or member.name in files:
                raise RuntimeError("Недопустимая запись в архиве восстановления")
            files.add(member.name)
            member.mode = 0o600
            with closing(saved.extractfile(member)) as data:
                staged.addfile(member, data)
    if required - files:
        raise RuntimeError("В резервной копии отсутствуют файлы для восстановления")
    with destination.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


class Kubernetes:
    def configure_cluster(self, host, restore=None):
        archive = self.local / "configuration.tar"
        with tarfile.open(archive, "w") as bundle:
            for directory in ("portal", "kubernetes"):
                bundle.add(ROOT / directory, arcname=directory)
            for name in ("bootstrap", "join", "portal", "backup", "restore"):
                bundle.add(ROOT / "scripts" / f"{name}.sh", arcname=f"scripts/{name}.sh")
        if restore:
            path, digest = restore
            self.ssh(EDGE, "install -d -m 700 /home/ubuntu/dz12-recovery")
            self.copy(path, f"{EDGE}:dz12-recovery/snapshot.tar.gz")
            remote = "/home/ubuntu/dz12-recovery/snapshot.tar.gz"
            self.ssh(EDGE, f"printf '%s  %s\\n' {digest} {remote} | sha256sum -c - >/dev/null"
                     " && sudo install -d -m 700 /var/lib/dz12-restore /etc/kubernetes"
                     f" && sudo tar -xzf {remote} -C /var/lib/dz12-restore"
                     " && sudo cp -a /var/lib/dz12-restore/kubernetes/pki /etc/kubernetes/"
                     f" && rm -f {remote}")
        for node, ip in NODE_IPS.items():
            self.copy(archive, f"{node}:configuration.tar")
            self.ssh(node, "sudo install -d -m 755 /opt/dz12 && "
                           "sudo tar -xf /home/ubuntu/configuration.tar -C /opt/dz12 && "
                           "rm -f /home/ubuntu/configuration.tar")
            print(f"{node}. Подготовка kubeadm и containerd", flush=True)
            self.start_job(node, "bootstrap", f"/bin/bash /opt/dz12/scripts/bootstrap.sh {node[5:]} {ip}")
        for node in NODE_IPS:
            self.wait_job(node, "bootstrap")

        if restore:
            print("Восстановление etcd и проверка ресурсов Kubernetes", flush=True)
            self.start_job(EDGE, "restore", "/bin/bash /opt/dz12/scripts/restore.sh")
            try:
                self.wait_job(EDGE, "restore")
            except RuntimeError:
                print(self.ssh(EDGE, "sudo journalctl -u dz12-restore -o cat --no-pager | "
                                     "grep -Ei 'error|failed|not found|still running' | tail -12 || true"),
                      flush=True)
                raise
            print(self.ssh(EDGE, "sudo journalctl -u dz12-restore -o cat --no-pager | "
                                 "grep -E '^(Before recovery:|Restored etcd revision:|"
                                 "[a-z]+(\\.[a-z0-9.-]+)?/[a-z0-9-]+$)'"), flush=True)
            self.ssh(EDGE, "kubectl delete node dz12-web --ignore-not-found")

        print("Настройка сети подов и подключение рабочего узла", flush=True)
        self.ssh(EDGE, f"kubectl apply -f {FLANNEL}", timeout=90)
        if self.ssh(WORKER, "sudo test -s /etc/kubernetes/kubelet.conf && echo joined || true") != "joined":
            token = self.ssh(EDGE, "sudo kubeadm token create --ttl 10m")
            ca_hash = self.ssh(
                EDGE, "bash -o pipefail -c 'sudo openssl x509 -in /etc/kubernetes/pki/ca.crt -pubkey -noout "
                      "| openssl pkey -pubin -outform DER | sha256sum | cut -d \" \" -f1'",
            )
            join_config = json.dumps({
                "apiVersion": "kubeadm.k8s.io/v1beta4", "kind": "JoinConfiguration",
                "discovery": {"bootstrapToken": {
                    "token": token, "apiServerEndpoint": f"{NODE_IPS[EDGE]}:6443",
                    "caCertHashes": [f"sha256:{ca_hash}"],
                }},
                "nodeRegistration": {"name": WORKER},
            })
            self.send_join_configuration(WORKER, join_config)
            self.start_job(WORKER, "join", "/bin/bash /opt/dz12/scripts/join.sh")
            try:
                self.wait_job(WORKER, "join")
            except RuntimeError:
                if restore:
                    print(self.ssh(WORKER, "sudo journalctl -u dz12-join -o cat --no-pager | "
                                           "grep -E '^error execution phase|already exists|certificate' | "
                                           "sed -E 's/[a-z0-9]{6}\\.[a-z0-9]{16}/[redacted]/g' | tail -5 || true"),
                          flush=True)
                raise
        self.ssh(EDGE, "kubectl wait --for=condition=Ready node/dz12-edge node/dz12-web --timeout=300s",
                 timeout=320)
        print("Развёртывание WordPress, Ingress и резервного копирования", flush=True)
        self.start_job(EDGE, "portal", f"/bin/bash /opt/dz12/scripts/portal.sh {host}", refresh=True)
        self.wait_job(EDGE, "portal")
        self.copy(f"{EDGE}:portal.crt", self.local / "portal.crt")
        self.export_backup()

    def export_backup(self):
        with NamedTemporaryFile(dir=self.local, delete=False) as handle:
            path = Path(handle.name)
        try:
            self.copy(f"{EDGE}:/var/lib/dz12/backup/latest.tar.gz", path)
            verify_backup(path)
            target = self.local / self.context.get("backup_output", "cluster-backup.tar.gz")
            path.replace(target)
            return target
        finally:
            path.unlink(missing_ok=True)

    def verify(self):
        host = self.ready_host()
        print(self.ssh(EDGE, "kubectl get nodes -o wide && kubectl -n portal get pods,pvc,ingress -o wide"))
        self.ssh(EDGE, "kubectl wait --for=condition=Ready node/dz12-edge node/dz12-web --timeout=60s && "
                       "for app in traefik wordpress mariadb; do "
                       "kubectl -n portal rollout status deployment/$app --timeout=60s || exit; done",
                 timeout=250)
        context = ssl.create_default_context(cafile=str(self.local / "portal.crt"))
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))

        def fetch(url):
            if (urlsplit(url).scheme, urlsplit(url).netloc) != ("https", host):
                raise RuntimeError("Ссылка ведёт за пределы портала")
            with opener.open(url, timeout=20) as response:
                if (urlsplit(response.url).scheme, urlsplit(response.url).netloc) != ("https", host):
                    raise RuntimeError("Портал перенаправил запрос на другой узел")
                return response.read().decode("utf-8")

        for slug in verify_portal(ROOT / "portal/materials.xml", host, fetch):
            print(f"Материал проверен: {slug}", flush=True)
        if 'id="loginform"' not in fetch(f"https://{host}/wp-login.php"):
            raise RuntimeError("Форма входа WordPress недоступна")
        print("Проверка таймера и создание свежего снимка etcd", flush=True)
        self.ssh(EDGE, "systemctl is-active --quiet dz12-backup.timer && "
                       "sudo systemctl start dz12-backup.service", timeout=180)
        target = self.export_backup()
        print(f"Снимок etcd и манифесты сохранены в .local/{target.name}", flush=True)
