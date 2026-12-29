"""Deploy, verify and destroy the two-node Kubernetes lab."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import re
import shutil
import ssl
import hashlib
import subprocess
import sys
import time
from urllib.request import Request, urlopen
from uuid import uuid4

from kubernetes import Kubernetes, stage_restore
from progress import Stage, report
from yc_profile import require_private_file

ROOT = Path(__file__).resolve().parents[1]
NODES = ("dz12-edge", "dz12-web")
API_TYPES = {
    "yandex_compute_instance": ("compute", "instance"),
    "boot_disk": ("compute", "disk"),
    "yandex_function": ("serverless", "function"),
    "yandex_vpc_gateway": ("vpc", "gateway"),
    "yandex_vpc_network": ("vpc", "network"),
    "yandex_vpc_route_table": ("vpc", "route-table"),
    "yandex_vpc_security_group": ("vpc", "security-group"),
    "yandex_vpc_subnet": ("vpc", "subnet"),
}
OWNED = {
    "yandex_compute_instance": set(NODES),
    "yandex_function": {"otus-dz12-ip-probe"},
    "yandex_vpc_gateway": {"otus-dz12-nat"},
    "yandex_vpc_network": {"otus-dz12"},
    "yandex_vpc_route_table": {"otus-dz12-egress"},
    "yandex_vpc_security_group": {"otus-dz12-edge", "otus-dz12-web"},
    "yandex_vpc_subnet": {"otus-dz12-edge", "otus-dz12-web"},
}
GUEST_STAGES = {
    "base-packages": "Установка базовых пакетов",
    "kubernetes-packages": "Установка пакетов Kubernetes",
    "control-plane": "Запуск управляющего узла kubeadm",
    "worker-join": "Регистрация рабочей ВМ в кластере",
    "portal-config": "Применение конфигурации портала",
    "portal-pods": "Ожидание MariaDB и WordPress",
    "portal-materials": "Обновление и импорт материалов",
    "portal-ingress": "Запуск HTTP и HTTPS для портала",
    "portal-backup": "Создание снимка etcd",
    "restore-stop": "Остановка компонентов управляющего узла",
    "restore-etcd": "Восстановление снимка etcd",
    "restore-api": "Проверка восстановленных объектов через API",
}
YC_OPERATIONS = {
    ("config", "get", "cloud-id"): "чтение облака из профиля",
    ("config", "get", "folder-id"): "чтение каталога из профиля",
    ("resource-manager", "folder", "get"): "проверка каталога",
    ("iam", "create-token"): "получение IAM-токена",
    ("compute", "instance", "list"): "проверка списка ВМ",
    ("compute", "disk", "list"): "проверка списка дисков",
    ("compute", "zone", "list"): "проверка доступности зон",
    ("compute", "image", "get-latest-from-family"): "выбор образа Ubuntu",
    ("compute", "instance", "get-serial-port-output"): "чтение открытого ключа SSH из консоли ВМ",
    ("quota-manager", "quota-limit", "list"): "проверка квот",
    ("serverless", "function", "list"): "проверка списка облачных функций",
    ("vpc", "network", "list"): "проверка списка сетей",
    ("vpc", "subnet", "list"): "проверка списка подсетей",
    ("vpc", "gateway", "list"): "проверка списка шлюзов",
    ("vpc", "route-table", "list"): "проверка списка таблиц маршрутизации",
    ("vpc", "security-group", "list"): "проверка списка групп безопасности",
}


class ConnectionLost(RuntimeError):
    """SSH transport failed before a remote result could be confirmed."""


class YcEndpointTimeout(RuntimeError):
    """Terraform could not configure the provider before using the API."""


def run(*args, progress=None, **options):
    if progress:
        with Stage(progress):
            return run_command(*args, **options)
    return run_command(*args, **options)


def run_command(*args, env=None, capture=True, timeout=600, input_text=None):
    executable = Path(args[0]).stem.lower()
    remote = executable in ("ssh", "scp")
    try:
        result = subprocess.run(
            [str(arg) for arg in args], cwd=ROOT, env=env, capture_output=capture,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
            input=input_text, check=False,
        )
    except FileNotFoundError as error:
        raise RuntimeError(f"Не найдена команда: {Path(args[0]).name}") from error
    except subprocess.TimeoutExpired as error:
        if remote:
            raise ConnectionLost(f"{executable}: нет ответа за {timeout} с") from None
        raise TimeoutError(f"{executable}: нет ответа за {timeout} с") from None
    if result.returncode:
        if executable == "terraform" and capture:
            diagnostic = (result.stderr or "").lower()
            if (diagnostic.count("error: failed to configure") == 1
                    and "failed to list endpoints" in diagnostic
                    and "i/o timeout" in diagnostic
                    and not re.search(r": (Creating|Modifying|Destroying)\.\.\.", result.stdout)):
                raise YcEndpointTimeout("Провайдер Terraform не смог подключиться к API YC")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
        if remote:
            diagnostic = (result.stderr or "").lower()
            if any(marker in diagnostic for marker in (
                "host key verification failed", "host identification has changed",
                "permission denied", "no matching host key",
            )):
                raise RuntimeError(f"{executable}: проверьте ключ узла и права доступа")
            if result.returncode == 255 or any(marker in diagnostic for marker in (
                "connection closed", "connection reset", "broken pipe",
                "connection timed out", "connection refused",
            )):
                raise ConnectionLost(f"{executable}: соединение прервано")
        raise RuntimeError(f"{Path(args[0]).name} завершился с кодом {result.returncode}")
    if executable == "terraform" and capture and result.stderr and args[2] in ("plan", "apply"):
        print(result.stderr, file=sys.stderr, end="")
    return result.stdout.strip() if capture else ""


def log(message):
    print(message, flush=True)


def tool(name, bundled):
    standalone = ROOT / ".tools" / f"{name}.exe"
    if standalone.is_file():
        return str(standalone)
    exe = ROOT / ".local/tools" / bundled / f"{name}.exe"
    return str(exe) if exe.is_file() else (shutil.which(name) or name)


def load_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else default


def public_cidr(value):
    network = ipaddress.IPv4Network(value)
    if (str(network) != value or network.prefixlen != 32
            or not network.network_address.is_global or network.network_address.is_multicast):
        raise ValueError("Для доступа укажите отдельный публичный IPv4 /32")
    return value


def confirmed_inventory(state):
    inventory = {kind: set() for kind in API_TYPES}
    for resource in state.get("resources", []):
        if resource["mode"] != "managed":
            continue
        kind = resource["type"]
        if kind not in OWNED or resource.get("module"):
            raise RuntimeError(f"Неизвестный ресурс в state: {kind}")
        for instance in resource["instances"]:
            value = instance["attributes"]
            if not value.get("id") or value.get("name") not in OWNED[kind]:
                raise RuntimeError(f"Не подтверждена принадлежность ресурса: {kind}")
            inventory[kind].add(value["id"])
            if kind == "yandex_compute_instance":
                inventory["boot_disk"].add(value["boot_disk"][0]["disk_id"])
    return {kind: sorted(ids) for kind, ids in inventory.items() if ids}


class Lab(Kubernetes):
    def __init__(self):
        self.local = ROOT / ".local"
        self.local.mkdir(exist_ok=True)
        self.tf = tool("terraform", "tf")
        self.profile = self.local / "yc/config.yaml"
        require_private_file(self.profile)
        self.yc = ROOT / ".tools/bin/yc.exe"
        self.env = {key: value for key, value in os.environ.items()
                    if not key.upper().startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG", "YC_"))
                    and key.upper() not in ("TF_DATA_DIR", "TF_WORKSPACE")}
        self.env["PATH"] = os.pathsep.join(
            [str(Path(self.yc).resolve().parent), str(Path(self.tf).resolve().parent),
             self.env.get("PATH", "")]
        )
        self.cloud = self.yc_run("config", "get", "cloud-id")
        self.folder = self.yc_run("config", "get", "folder-id")
        if not all(re.fullmatch(r"[a-z0-9]+", value) for value in (self.cloud, self.folder)):
            raise RuntimeError("Выберите облако и каталог в профиле YC")
        self.scope = f"{self.cloud}-{self.folder}"
        self.scope_path = self.local / "scope"
        if self.scope_path.is_file() and self.scope_path.read_text().strip() != self.scope:
            raise RuntimeError("Стенд привязан к другому облаку или каталогу")
        self.state_path = ROOT / "terraform/terraform.tfstate"
        self.context_path = self.local / "lab.json"
        self.inventory_path = self.local / "delete-inventory.json"
        if self.inventory() and not self.scope_path.is_file():
            raise RuntimeError("Отсутствует привязка state к области YC")
        self.context = load_json(self.context_path, {})
        self.key = self.local / "run-key"
        self.env.update(TF_VAR_cloud_id=self.cloud, TF_VAR_folder_id=self.folder)

    def yc_run(self, *args):
        env = self.env.copy()
        for key in ("YC_TOKEN", "YC_PROFILE", "YC_CLOUD_ID", "YC_FOLDER_ID"):
            env.pop(key, None)
        env.pop("GOMAXPROCS", None)
        env.update(YC_DISABLE_UPDATE="true", YC_TRACE_LOG_PATH="NUL")
        operation = YC_OPERATIONS.get(args[:3], "вызов API Yandex Cloud")
        try:
            return run(self.yc, "--config", self.profile, *args, env=env,
                       progress=f"YC CLI: {operation}")
        except RuntimeError as error:
            raise RuntimeError(f"YC CLI: {operation}: {error}") from None

    def cloud_json(self, *args):
        return json.loads(self.yc_run(*args, "--format", "json"))

    def listing(self, *args):
        return self.cloud_json(*args, "list", "--folder-id", self.folder)

    def state(self):
        return load_json(self.state_path, {})

    def inventory(self):
        return confirmed_inventory(self.state())

    def tf_run(self, *args, capture=True):
        operations = {"plan": "построение плана", "apply": "применение плана",
                      "show": "чтение плана", "output": "чтение выходных параметров"}
        return run(self.tf, "-chdir=terraform", *args, env=self.env, capture=capture,
                   progress=f"Terraform: {operations[args[0]]}")

    def apply_plan(self, path, *variables):
        for command, arguments in (
            ("plan", (f"-out={path}", *variables)),
            ("apply", (path,)),
        ):
            if command == "apply":
                changes = json.loads(self.tf_run("show", "-json", path)).get("resource_changes", [])
                if any("delete" in change["change"]["actions"] for change in changes):
                    raise RuntimeError("План предусматривает удаление или замену ресурсов")
            for attempt in range(3):
                try:
                    output = self.tf_run(command, "-no-color", "-input=false", *arguments)
                    for line in output.splitlines():
                        if line.startswith(("Plan:", "Apply complete!", "No changes.")):
                            log(line)
                    break
                except YcEndpointTimeout:
                    if attempt == 2:
                        raise
                    log(f"API YC не ответил. Повтор Terraform {command} ({attempt + 1}/2).")
                    time.sleep(5 * (attempt + 1))

    def authenticate(self):
        folder = self.cloud_json("resource-manager", "folder", "get", self.folder)
        if folder["cloud_id"] != self.cloud:
            raise RuntimeError("Выбранный каталог принадлежит другому облаку")
        self.env["YC_TOKEN"] = self.yc_run("iam", "create-token")

    def observe_address(self):
        probe = self.tf_run("output", "-raw", "probe_id")
        if not re.fullmatch(r"[a-z0-9]+", probe):
            raise RuntimeError("Некорректный ID функции определения адреса")
        nonce = uuid4().hex
        request = Request(f"https://functions.yandexcloud.net/{probe}?nonce={nonce}",
                          headers={"Authorization": f"Bearer {self.env['YC_TOKEN']}"})
        with Stage("Определение публичного IPv4 через Cloud Function"):
            with urlopen(request, timeout=20) as response:
                reply = json.load(response)
            if not isinstance(reply, dict) or reply.get("nonce") != nonce:
                raise RuntimeError("Ответ функции определения адреса не соответствует запросу")
            return public_cidr(f"{reply.get('ip')}/32")

    def provision(self):
        observations = self.local / f"observed-{self.scope}.txt"
        policy = self.local / "admin-cidrs.txt"

        def addresses(path):
            return {public_cidr(line) for line in path.read_text(
                encoding="utf-8-sig").splitlines() if line.strip()} if path.is_file() else set()

        seen = addresses(observations)
        allowed = addresses(policy)
        if not (ROOT / "terraform/.terraform/providers").is_dir():
            raise RuntimeError("Выполните setup.ps1, чтобы установить провайдеры Terraform")
        inventory = self.inventory()
        if not (inventory.keys() - {"yandex_function"}):
            probe_plan = self.local / "probe.tfplan"
            try:
                log("Подготовка приватной функции определения IPv4")
                self.apply_plan(probe_plan, "-var=probe_only=true")
            finally:
                probe_plan.unlink(missing_ok=True)
        seen.add(self.observe_address())
        observations.write_text("".join(f"{cidr}\n" for cidr in sorted(seen)), encoding="ascii")
        cidrs = sorted(seen | allowed)
        access = self.local / "access.tfvars.json"
        access.write_text(json.dumps({"admin_cidrs": cidrs}), encoding="utf-8")
        plan = self.local / "deploy.tfplan"
        try:
            log("Развёртывание ресурсов стенда")
            self.apply_plan(plan, f"-var-file={access}")
        finally:
            plan.unlink(missing_ok=True)

    def zone(self):
        if self.context.get("zone"):
            return self.context["zone"]
        if self.inventory():
            raise RuntimeError("Для существующего state требуется сохранённое размещение")
        subnets = [ipaddress.ip_network(cidr) for subnet in self.listing("vpc", "subnet")
                   for cidr in subnet.get("v4_cidr_blocks", [])]
        for cidr in ("10.82.1.0/24", "10.82.2.0/24"):
            if any(network.overlaps(ipaddress.ip_network(cidr)) for network in subnets):
                raise RuntimeError(f"Пересечение с подсетью {cidr}")
        for kind, names in OWNED.items():
            if any(item.get("name") in names for item in self.listing(*API_TYPES[kind])):
                raise RuntimeError(f"В каталоге уже есть ресурс с именем ДЗ12: {kind}")
        image = self.cloud_json(
            "compute", "image", "get-latest-from-family", "ubuntu-2404-lts",
            "--folder-id", "standard-images",
        )
        if image["status"] != "READY" or int(image["min_disk_size"]) > 20 * 1024**3:
            raise RuntimeError("Образ Ubuntu не подходит для стенда")
        available = {zone["id"] for zone in self.cloud_json("compute", "zone", "list")
                     if zone["status"] == "UP"}

        def quota(service):
            entries = self.cloud_json(
                "quota-manager", "quota-limit", "list", "--service", service,
                "--resource-type", "resource-manager.cloud", "--resource-id", self.cloud,
            )["quota_limits"]
            return {q["quota_id"]: q["limit"] - q.get("usage", 0) for q in entries}

        for service, limits in (
            ("vpc", {"networks": 1, "subnets": 2, "securityGroups": 2, "routeTables": 1,
                     "sharedEgressGateways": 1, "externalAddresses": 1}),
            ("serverless-functions", {"serverless.functions.count": 1}),
        ):
            pool = quota(service)
            for name, count in limits.items():
                key = f"vpc.{name}.count" if service == "vpc" else name
                if pool.get(key, 0) < count:
                    raise RuntimeError(f"Недостаточна квота {key}")
        compute = quota("compute")
        if compute.get("compute.instances.count", 0) < 2 or compute.get("compute.disks.count", 0) < 2:
            raise RuntimeError("Недостаточна квота ВМ или дисков")
        for zone in ("ru-central1-a", "ru-central1-d"):
            requirements = {"hddDisks.size": 40 * 1024**3, "instanceCores.count": 4,
                            "instanceMemory.size": 8 * 1024**3}
            missing = [key for key, count in requirements.items()
                       if compute.get(f"compute.{key}.{zone}", 0) < count]
            if zone in available and not missing:
                return zone
            log(f"{zone}: недостаточная квота {', '.join(missing)}"
                if missing else f"{zone}: зона недоступна")
        raise RuntimeError("Подходящая зона не найдена")

    def save_context(self):
        self.scope_path.write_text(self.scope + "\n", encoding="ascii")
        self.context_path.write_text(json.dumps(self.context), encoding="utf-8")

    def wait(self, label, action, seconds=120):
        with Stage(label):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if action():
                    return
                time.sleep(4)
            raise TimeoutError(f"Истекло время ожидания: {label}")

    def remote(self, executable, *args, timeout, retry=True):
        attempts = 3 if retry else 1
        for attempt in range(attempts):
            try:
                return run(executable, "-F", self.local / "ssh_config", *args, timeout=timeout)
            except ConnectionLost:
                if attempt + 1 == attempts:
                    raise
                log(f"{executable}: переподключение ({attempt + 1}/{attempts - 1})")
                time.sleep(4)

    def ssh(self, node, command, *, timeout=25, retry=True):
        return self.remote("ssh", node, command, timeout=timeout, retry=retry)

    def send_join_configuration(self, node, configuration):
        run("ssh", "-F", self.local / "ssh_config", node,
            "sudo sh -c 'umask 077; cat > /run/.dz12-join.yaml && "
            "mv /run/.dz12-join.yaml /run/dz12-join.yaml'",
            input_text=configuration, timeout=25)

    def copy(self, source, destination):
        if isinstance(source, Path):
            source = source.relative_to(ROOT).as_posix()
        if isinstance(destination, Path):
            destination = destination.relative_to(ROOT).as_posix()
        with Stage("Передача файла по SCP"):
            self.remote("scp", source, destination, timeout=45)

    def configure_ssh(self):
        edge = self.tf_run("output", "-raw", "edge_public_ip")
        ipaddress.IPv4Address(edge)
        owned = self.inventory()["yandex_compute_instance"]
        nodes = {item["name"]: item["id"] for item in self.listing("compute", "instance")
                 if item["id"] in owned}
        if set(nodes) != set(NODES):
            raise RuntimeError("ВМ state не совпали с инвентарём каталога")
        known = {}

        def get_keys():
            for node, resource_id in nodes.items():
                if node in known:
                    continue
                serial = self.yc_run("compute", "instance", "get-serial-port-output",
                                     "--id", resource_id, "--port", "1")
                match = re.search(r"^ssh-ed25519 [A-Za-z0-9+/=]+", serial, re.M)
                if match:
                    known[node] = match[0]
            return len(known) == len(nodes)

        self.wait("открытые ключи SSH из консоли YC", get_keys)
        local = self.local.as_posix()
        (self.local / "known_hosts").write_text(
            "".join(f"{node} {key}\n" for node, key in known.items()), encoding="ascii"
        )
        (self.local / "ssh_config").write_text(
            f"Host dz12-edge\n  HostName {edge}\n  HostKeyAlias dz12-edge\n"
            "Host dz12-web\n  HostName 10.82.1.11\n  HostKeyAlias dz12-web\n"
            "  ProxyJump dz12-edge\nHost dz12-edge dz12-web\n  User ubuntu\n"
            f'  UserKnownHostsFile "{local}/known_hosts"\n  IdentityFile "{local}/run-key"\n'
            "  GlobalKnownHostsFile none\n  HostKeyAlgorithms ssh-ed25519\n"
            "  StrictHostKeyChecking yes\n  BatchMode yes\n  ConnectTimeout 8\n"
            "  ServerAliveInterval 5\n  ServerAliveCountMax 2\n",
            encoding="utf-8",
        )
        self.context["edge"] = edge
        self.save_context()
        for node in NODES:
            def connected():
                try:
                    self.ssh(node, "true", retry=False)
                except ConnectionLost:
                    return False
                return True
            self.wait(f"SSH {node}", connected)
        cidrs = load_json(self.local / "access.tfvars.json")["admin_cidrs"]
        source = self.ssh("dz12-edge", "printenv SSH_CONNECTION").split()[0]
        if f"{source}/32" not in cidrs:
            raise RuntimeError("Фактический адрес SSH отсутствует в списке доступа")

    def start_job(self, node, name, command, refresh=False):
        unit = f"dz12-{name}"
        state = self.ssh(node, f"systemctl is-active {unit} || true")
        if state in ("activating", "active") and not refresh:
            return
        if state == "activating":
            return
        self.ssh(node, f"sudo systemctl stop {unit} 2>/dev/null || true; "
                       f"sudo systemctl reset-failed {unit} 2>/dev/null || true")
        # A retry checks the unique unit name before submitting. If the first
        # submission succeeded but its reply was lost, reuse that unit.
        self.ssh(node, f"case $(systemctl is-active {unit}) in active|activating) exit 0;; esac; "
                       f"sudo systemd-run --no-block --unit={unit} -p Type=oneshot "
                       f"-p RemainAfterExit=yes {command}")

    def wait_job(self, node, name):
        shown = set()

        def ready():
            try:
                state = self.ssh(
                    node, f"systemctl show dz12-{name} -p ActiveState -p Result --value && "
                    f"{{ invocation=$(systemctl show dz12-{name} -p InvocationID --value); "
                    "if [ -n \"$invocation\" ]; then "
                    "sudo journalctl \"_SYSTEMD_INVOCATION_ID=$invocation\" -o cat --no-pager "
                    "| grep -E '^DZ12_STAGE:[a-z-]+$' || true; fi; }", retry=False,
                ).splitlines()
            except ConnectionLost:
                return False
            for line in state:
                if line.startswith("DZ12_STAGE:"):
                    marker = line.removeprefix("DZ12_STAGE:")
                    if marker in GUEST_STAGES and marker not in shown:
                        report(f"[этап] {node}: {GUEST_STAGES[marker]}")
                        shown.add(marker)
            if "failed" in state or "exit-code" in state:
                raise RuntimeError(f"{node}: задание dz12-{name} завершилось с ошибкой")
            return "active" in state and "success" in state
        self.wait(f"{node}: {name}", ready, seconds=900)

    def deploy(self, restore_backup=None):
        if restore_backup is None:
            if self.context.get("backup_output") and not self.context.get("portal_host"):
                raise RuntimeError("Восстановление прервано. Удалите незавершённый стенд")
            self.deploy_lab()
            return
        if self.inventory() or self.inventory_path.exists():
            raise RuntimeError("Восстановление требует нового стенда")
        with NamedTemporaryFile(dir=self.local, suffix=".tar.gz", delete=False) as handle:
            staged = Path(handle.name)
        try:
            digest = stage_restore(restore_backup, staged)
            self.context["backup_output"] = f"cluster-backup-restored-{uuid4().hex[:12]}.tar.gz"
            self.deploy_lab((staged, digest))
        finally:
            staged.unlink(missing_ok=True)

    def deploy_lab(self, restore=None):
        self.authenticate()
        if self.inventory_path.exists():
            raise RuntimeError("Сначала завершите начатое удаление")
        self.context["zone"] = self.zone()
        if not self.key.exists():
            if self.inventory():
                raise RuntimeError("У существующего стенда отсутствует локальный SSH-ключ")
            run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key)
        self.env.update(
            TF_VAR_ssh_public_key=self.key.with_suffix(".pub").read_text().strip(),
            TF_VAR_zone=self.context["zone"],
        )
        self.save_context()
        log(f"Развёртывание YC в {self.context['zone']}")
        self.provision()
        self.configure_ssh()
        host = str(ipaddress.IPv4Address(self.context["edge"]))
        self.configure_cluster(host, restore)
        self.context["portal_host"] = host
        self.save_context()
        log(f"Портал готов по адресу http://{host}/")

    def test_cycle(self):
        if self.inventory() or self.inventory_path.exists():
            raise RuntimeError("test-cycle требует отсутствия действующего или незавершённого стенда")
        try:
            self.deploy()
            self.verify()
        finally:
            if self.inventory() or self.inventory_path.exists():
                self.destroy()

    def ready_host(self):
        return local_host()

    def destroy(self):
        self.authenticate()
        current = self.inventory()
        saved = load_json(self.inventory_path, {})
        if saved and any(set(ids) - set(saved.get(kind, [])) for kind, ids in current.items()):
            raise RuntimeError("В state появились ресурсы вне сохранённой области удаления")
        inventory = saved or current
        if not inventory:
            log("Управляемых ресурсов в state нет")
            return
        self.inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
        self.env.update(TF_VAR_zone=self.context.get("zone", "ru-central1-a"),
                        TF_VAR_ssh_public_key="")
        access = self.local / "access.tfvars.json"
        variables = [f"-var-file={access}"] if access.is_file() else []
        if current:
            plan = self.local / "destroy.tfplan"
            self.tf_run("plan", "-destroy", "-input=false", f"-out={plan}", *variables)
            self.tf_run("apply", "-input=false", plan, capture=False)
        if self.inventory():
            raise RuntimeError("Управляемый state не пуст")
        for kind, ids in inventory.items():
            if any(item["id"] in ids for item in self.listing(*API_TYPES[kind])):
                raise RuntimeError(f"YC всё ещё видит ресурсы: {kind}")
        log("Удаление подтверждено по state и API Yandex Cloud")
        for path in (self.state_path, self.state_path.with_suffix(".tfstate.backup"),
                     ROOT / "terraform/.terraform/ip-probe.zip",
                     self.context_path, self.scope_path, self.key, self.key.with_suffix(".pub"),
                     access, *(self.local / name for name in (
                         "known_hosts", "ssh_config", "configuration.tar", "portal.crt",
                         "destroy.tfplan", "deploy.tfplan",
                     ))):
            path.unlink(missing_ok=True)
        self.inventory_path.unlink()


def local_host():
    context = load_json(ROOT / ".local/lab.json", {})
    state = load_json(ROOT / "terraform/terraform.tfstate", {})
    inventory = confirmed_inventory(state)
    host = context.get("portal_host")
    value = state.get("outputs", {}).get("edge_public_ip", {}).get("value")
    if len(inventory.get("yandex_compute_instance", ())) != 2 or not host or host != value:
        raise RuntimeError("Сначала завершите deploy для этого стенда")
    return str(ipaddress.IPv4Address(host))


def handoff(command):
    host = local_host()
    if command == "open":
        certificate = ROOT / ".local/portal.crt"
        if not certificate.is_file():
            raise RuntimeError("Сертификат отсутствует. Повторите deploy")
        log(f"Портал: http://{host}/")
        log(f"Вход: https://{host}/wp-login.php")
        log(f"Сертификат TLS находится в {certificate}")
        der = ssl.PEM_cert_to_DER_cert(certificate.read_text(encoding="ascii"))
        log(f"SHA-256 сертификата {hashlib.sha256(der).hexdigest()}")
    else:
        config = ROOT / ".local/ssh_config"
        if not all((config.parent / name).is_file()
                   for name in ("ssh_config", "known_hosts", "run-key")):
            raise RuntimeError("Локальные данные SSH отсутствуют")
        log(f"Подключение к dz12-edge ({host}). Для выхода используйте exit.")
        subprocess.run(["ssh", "-F", str(config), "dz12-edge"], cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("deploy", "open", "ssh", "verify", "destroy", "test-cycle"))
    parser.add_argument("--yc-profile", action="store_true",
                        help="использовать профиль YC CLI из .local/yc/config.yaml")
    parser.add_argument("--restore-backup", type=Path,
                        help="восстановить Kubernetes из архива на новом стенде")
    args = parser.parse_args()
    if args.restore_backup is not None and args.command != "deploy":
        parser.error("--restore-backup применяется только к deploy")
    deploy_started = False
    try:
        local = ROOT / ".local"
        local.mkdir(exist_ok=True)
        lock = local / "lab.lock"
        try:
            lock.mkdir()
        except FileExistsError as error:
            raise RuntimeError("Другая команда уже работает со стендом") from error
        try:
            if args.command in ("open", "ssh"):
                handoff(args.command)
                return
            if not args.yc_profile:
                parser.error("укажите --yc-profile")
            lab = Lab()
            deploy_started = args.command == "deploy"
            if deploy_started:
                lab.deploy(args.restore_backup)
            else:
                getattr(lab, args.command.replace("-", "_"))()
        finally:
            lock.rmdir()
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError) as error:
        message = str(error)
        if deploy_started and args.restore_backup is not None:
            message += "\nПри наличии созданных ресурсов завершите их удаление командой destroy."
        elif deploy_started:
            message += (
                "\nУстраните причину ошибки и повторите из этого же клона с тем же профилем YC:"
                "\n  poetry run python scripts/lab.py deploy --yc-profile"
                "\nСохраните .local и Terraform state, если он уже создан."
            )
        sys.exit(message)


if __name__ == "__main__":
    main()
