"""Install the pinned Terraform binary for Windows x86-64."""

import hashlib
import io
from pathlib import Path
import platform
import subprocess
from urllib.request import urlopen
from zipfile import ZipFile

VERSION = "1.13.5"


def main():
    if platform.system() != "Windows" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise SystemExit("Автоматическая установка Terraform рассчитана на Windows x64")
    target = Path(__file__).resolve().parents[1] / ".tools/terraform.exe"
    if target.is_file():
        result = subprocess.run([target, "version", "-json"], capture_output=True, check=True)
        import json
        if json.loads(result.stdout)["terraform_version"] != VERSION:
            raise SystemExit(f"Ожидается Terraform {VERSION} в .tools/terraform.exe")
        return
    print(f"Загрузка Terraform {VERSION}", flush=True)
    base = f"https://releases.hashicorp.com/terraform/{VERSION}"
    filename = f"terraform_{VERSION}_windows_amd64.zip"
    with urlopen(f"{base}/terraform_{VERSION}_SHA256SUMS", timeout=60) as response:
        sums = dict((name, digest) for digest, name in
                    (line.split() for line in response.read().decode("ascii").splitlines() if line))
    with urlopen(f"{base}/{filename}", timeout=180) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != sums.get(filename):
        raise SystemExit("Контрольная сумма Terraform не совпала")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".part")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            temporary.write_bytes(archive.read("terraform.exe"))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
