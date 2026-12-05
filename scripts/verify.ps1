$ErrorActionPreference = "Stop"

$version = python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ([version]$version -lt [version]"3.12") {
    throw "MESA requires Python 3.12 or newer. Detected Python $version."
}

python -m pip install -e ".[test]" -r infra/requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

python -m pytest
if ($LASTEXITCODE -ne 0) { throw "MESA test suite failed." }

python infra/app.py
if ($LASTEXITCODE -ne 0) { throw "AWS CDK synthesis failed." }

Write-Host "MESA tests and CDK synthesis completed. No AWS deployment was performed."
