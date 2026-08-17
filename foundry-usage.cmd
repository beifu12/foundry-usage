@echo off
setlocal EnableExtensions EnableDelayedExpansion

set "SCRIPT_DIR=%~dp0"
set "VENV_DIR=%SCRIPT_DIR%.venv-windows"

where az >nul 2>&1
if errorlevel 1 (
    set "INSTALL_AZ="
    set /p "INSTALL_AZ=Azure CLI is not installed. Install it with winget now? [y/N] "
    if /I not "!INSTALL_AZ!"=="Y" (
        echo Azure CLI installation cancelled.
        exit /b 2
    )
    where winget >nul 2>&1
    if errorlevel 1 (
        echo winget is unavailable. Install Azure CLI from https://aka.ms/installazurecliwindows
        exit /b 2
    )
    winget install --exact --id Microsoft.AzureCLI --accept-package-agreements --accept-source-agreements
    if errorlevel 1 (
        echo Azure CLI installation failed.
        exit /b 2
    )
    where az >nul 2>&1
    if errorlevel 1 (
        echo Azure CLI was installed. Close this CMD window, open a new one, and run foundry-usage.cmd again.
        exit /b 0
    )
)

set "PYTHON_LAUNCHER="
where py >nul 2>&1
if not errorlevel 1 set "PYTHON_LAUNCHER=py -3"
if not defined PYTHON_LAUNCHER (
    where python >nul 2>&1
    if not errorlevel 1 set "PYTHON_LAUNCHER=python"
)
if not defined PYTHON_LAUNCHER (
    echo Python 3.10 or later is required. Install it from https://www.python.org/downloads/windows/
    exit /b 2
)

call %PYTHON_LAUNCHER% -c "import sys; raise SystemExit(sys.version_info < (3, 10))"
if errorlevel 1 (
    echo Python 3.10 or later is required.
    exit /b 2
)

if not exist "%VENV_DIR%\Scripts\python.exe" (
    call %PYTHON_LAUNCHER% -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo Failed to create the Python virtual environment.
        exit /b 2
    )
)

"%VENV_DIR%\Scripts\python.exe" -c "import azure.identity" >nul 2>&1
if errorlevel 1 (
    echo Installing required Python packages...
    "%VENV_DIR%\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet --requirement "%SCRIPT_DIR%requirements.txt"
    if errorlevel 1 (
        echo Failed to install Python dependencies.
        exit /b 2
    )
)

"%VENV_DIR%\Scripts\python.exe" "%SCRIPT_DIR%foundry_usage.py" %*
exit /b %ERRORLEVEL%
