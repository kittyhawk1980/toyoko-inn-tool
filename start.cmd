@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONDONTWRITEBYTECODE=1
set "PYEXE="
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "Get-AppxPackage OpenAI.CodexPrimaryRuntime* | Sort-Object Version -Descending | ForEach-Object { Join-Path $_.InstallLocation 'dependencies\python\python.exe' } | Where-Object { Test-Path $_ } | Select-Object -First 1"`) do set "PYEXE=%%P"
if not defined PYEXE set "PYEXE=python"
if /i "%~1"=="test" goto test
"%PYEXE%" app.py
goto end
:test
"%PYEXE%" -m unittest -v test_app
:end
if errorlevel 1 pause
