"""Protect the clone-local YC profile before using it."""

import base64
import os
from pathlib import Path
import subprocess


def run_powershell(script):
    env = {key: value for key, value in os.environ.items() if key.lower() != "psmodulepath"}
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                   check=True, capture_output=True, env=env)


def private_dir(path):
    if path.is_symlink() or path.is_junction():
        raise RuntimeError("Ссылки в пути профиля YC запрещены")
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        literal = str(path.resolve()).replace("'", "''")
        script = (
            "$ErrorActionPreference='Stop'; "
            "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User; "
            f"$acl=Get-Acl -LiteralPath '{literal}'; "
            "if($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value){exit 1}; "
            f"& icacls.exe '{literal}' /inheritance:r /grant:r ('*'+$sid.Value+':(OI)(CI)F') | Out-Null; "
            "if($LASTEXITCODE){exit 1}; "
            f"$acl=Get-Acl -LiteralPath '{literal}'; "
            "foreach($old in @($acl.GetAccessRules($true,$false,[Security.Principal.SecurityIdentifier])))"
            "{if($old.AccessControlType -eq 'Allow' -and $old.IdentityReference.Value -ne $sid.Value){"
            f"& icacls.exe '{literal}' /remove:g ('*'+$old.IdentityReference.Value) | Out-Null; "
            "if($LASTEXITCODE){exit 1}}}; "
            f"$actual=Get-Acl -LiteralPath '{literal}'; "
            "if(-not $actual.AreAccessRulesProtected){exit 1}; "
            "foreach($r in $actual.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))"
            "{if($r.AccessControlType -eq 'Allow' -and $r.IdentityReference.Value -ne $sid.Value){exit 1}}"
        )
        run_powershell(script)
    else:
        path.chmod(0o700)


def require_private_file(path):
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("Нет собственного профиля YC; выполните yc init для ДЗ12")
    if any(
        p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
        for p in (path.parent, path.parent.parent)
    ):
        raise RuntimeError("Ссылки в пути профиля YC запрещены")
    if os.name != "nt":
        if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise RuntimeError("Профиль YC должен быть доступен только владельцу")
        return
    literal = str(path).replace("'", "''")
    script = (
        "$ErrorActionPreference='Stop'; "
        "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        f"$acl=Get-Acl -LiteralPath '{literal}'; "
        "if($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid){exit 1}; "
        "$rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]); "
        "foreach($rule in $rules){if($rule.AccessControlType -eq 'Allow' -and "
        "$rule.IdentityReference.Value -ne $sid){exit 1}}"
    )
    try:
        run_powershell(script)
    except (OSError, subprocess.CalledProcessError):
        raise RuntimeError(
            "Проверьте владельца и права профиля YC: доступ только текущему пользователю"
        ) from None


if __name__ == "__main__":
    private_dir(Path(".local"))
    private_dir(Path(".local/yc"))
