"""Install the pinned Windows YC CLI into this clone."""

import hashlib
from pathlib import Path
from urllib.request import urlopen

URL = "https://storage.yandexcloud.net/yandexcloud-yc/release/1.50.0/windows/amd64/yc.exe"
SHA256 = "2612cc125614622acb2138d04eedcee9bf0a3ac30a056c534092d93a739a6982"


def main():
    target = Path(__file__).resolve().parents[1] / ".tools/bin/yc.exe"
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == SHA256:
        return
    print("Загрузка закреплённой версии YC CLI", flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".part")
    try:
        with urlopen(URL, timeout=180) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise SystemExit("Контрольная сумма YC CLI не совпала")
        temporary.write_bytes(data)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
