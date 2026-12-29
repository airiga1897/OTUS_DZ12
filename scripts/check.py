"""Run offline tests and validate the Terraform configuration."""

import subprocess
import sys

from lab import ROOT, run, tool


def main():
    subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=ROOT, check=True,
    )
    terraform = tool("terraform", "tf")
    run(terraform, "-chdir=terraform", "fmt", "-check", capture=False)
    if not (ROOT / "terraform/.terraform/providers").is_dir():
        sys.exit("Выполните setup.ps1, чтобы установить провайдеры Terraform")
    run(terraform, "-chdir=terraform", "validate", "-no-color", capture=False)
    run(terraform, "-chdir=terraform", "test", "-no-color", capture=False)


if __name__ == "__main__":
    main()
