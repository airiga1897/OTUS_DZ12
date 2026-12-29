[CmdletBinding()]
param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = Split-Path -Parent $PSScriptRoot
$jobs = @()
Push-Location $root
try {
    & $Python -c 'import sys; sys.exit(not ((3, 12) <= sys.version_info[:2] < (3, 15)))'
    if ($LASTEXITCODE) { throw 'Для ДЗ12 нужен Python 3.12–3.14.' }
    $pythonPath = & $Python -c 'import sys; print(sys.executable)'
    if ($LASTEXITCODE) { throw 'Не удалось определить путь к Python.' }
    $version = '2.4.1'
    $poetryDir = Join-Path (Get-Location).Path '.tools/poetry/Scripts'
    $localPoetry = Join-Path $poetryDir 'poetry.exe'
    $poetry = if (Test-Path -LiteralPath $localPoetry) {
        $localPoetry
    } else {
        (Get-Command poetry.exe -ErrorAction SilentlyContinue).Source
    }
    if (-not $poetry -or (& $poetry --version) -ne "Poetry (version $version)") {
        Write-Host "Установка Poetry $version в .tools/poetry"
        $jobs += Start-Job -Name 'Poetry' -ArgumentList $root,$pythonPath,$poetryDir,$version -ScriptBlock {
            param($root,$pythonPath,$poetryDir,$version)
            $ErrorActionPreference = 'Stop'
            Set-Location -LiteralPath $root
            & $pythonPath -m venv .tools/poetry
            if ($LASTEXITCODE) { throw 'Не удалось создать окружение для Poetry.' }
            & (Join-Path $poetryDir 'python.exe') -m pip install --disable-pip-version-check "poetry==$version"
            if ($LASTEXITCODE) { throw 'Не удалось установить Poetry.' }
        }
        $poetry = $localPoetry
    }
    foreach ($tool in @(@{Name='Terraform'; Script='install_terraform.py'}, @{Name='YC CLI'; Script='install_yc.py'})) {
        Write-Host "Подготовка $($tool.Name)"
        $jobs += Start-Job -Name $tool.Name -ArgumentList $root,$pythonPath,$tool.Script -ScriptBlock {
            param($root,$pythonPath,$installer)
            $ErrorActionPreference = 'Stop'
            Set-Location -LiteralPath $root
            & $pythonPath (Join-Path 'scripts' $installer)
            if ($LASTEXITCODE) { throw "Установщик $installer завершился с кодом $LASTEXITCODE." }
        }
    }
    $pending = @($jobs)
    while ($pending.Count) {
        $finished = Wait-Job -Job $pending -Any -Timeout 30
        if (!$finished) {
            Write-Host "[ожидание] Подготовка инструментов: $($pending.Name -join ', ')"
            continue
        }
        Receive-Job -Job $finished -ErrorAction Continue | Out-Host
        $pending = @($pending | Where-Object Id -ne $finished.Id)
    }
    $failed = @($jobs | Where-Object State -ne 'Completed')
    if ($failed.Count) { throw "Не удалось подготовить инструменты: $($failed.Name -join ', ')." }
    if ($poetry -eq $localPoetry -and $poetryDir -notin ($env:PATH -split ';')) {
        $env:PATH = "$poetryDir;$env:PATH"
    }
    $env:POETRY_VIRTUALENVS_IN_PROJECT = 'true'
    $env:POETRY_KEYRING_ENABLED = 'false'
    & $poetry env use $pythonPath
    if ($LASTEXITCODE) { throw 'Не удалось выбрать Python для .venv.' }
    & $poetry install --no-interaction
    if ($LASTEXITCODE) { throw 'Не удалось подготовить Poetry.' }
    & $poetry run python scripts/yc_profile.py
    if ($LASTEXITCODE) { throw 'Не удалось ограничить права каталога профиля YC.' }
    & ./.tools/terraform.exe -chdir=terraform init -input=false -lockfile=readonly
    if ($LASTEXITCODE) { throw 'Не удалось подготовить Terraform.' }
    Write-Host "`$env:YC_TRACE_LOG_PATH = 'NUL'"
    Write-Host './.tools/bin/yc.exe --config .local/yc/config.yaml init'
} finally {
    if ($jobs.Count) {
        $jobs | Where-Object State -in 'NotStarted','Running' | Stop-Job
        $jobs | Remove-Job
    }
    Pop-Location
}
