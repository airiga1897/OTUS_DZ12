"""Configure Kubernetes, install the portal and verify the cluster backup."""

from contextlib import closing
import json
from pathlib import Path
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


class Kubernetes:
    def configure_cluster(self, host):
        archive = self.local / "configuration.tar"
        with tarfile.open(archive, "w") as bundle:
            for directory in ("portal", "kubernetes"):
                bundle.add(ROOT / directory, arcname=directory)
            for name in ("bootstrap", "join", "portal", "backup"):
                bundle.add(ROOT / "scripts" / f"{name}.sh", arcname=f"scripts/{name}.sh")
        for node, ip in NODE_IPS.items():
            self.copy(archive, f"{node}:configuration.tar")
            self.ssh(node, "sudo install -d -m 755 /opt/dz12 && "
                           "sudo tar -xf /home/ubuntu/configuration.tar -C /opt/dz12 && "
                           "rm -f /home/ubuntu/configuration.tar")
            print(f"{node}. Подготовка kubeadm и containerd", flush=True)
            self.start_job(node, "bootstrap", f"/bin/bash /opt/dz12/scripts/bootstrap.sh {node[5:]} {ip}")
        for node in NODE_IPS:
            self.wait_job(node, "bootstrap")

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
            self.wait_job(WORKER, "join")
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
            path.replace(self.local / "cluster-backup.tar.gz")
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
        self.export_backup()
        print("Снимок etcd и манифесты сохранены в .local/cluster-backup.tar.gz", flush=True)
