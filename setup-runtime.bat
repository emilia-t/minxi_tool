@echo off
REM Rebuild the bundled runtime (portable Python + PySide6 with QtMultimedia). Needs internet.
REM Usage: double-click, or run  setup-runtime.bat  from cmd.
setlocal
cd /d "%~dp0"

set "VER=3.13.12"
REM QtMultimedia only ships in PySide6-Addons, so install the full PySide6 meta package.
set "PKG=PySide6==6.12.1"

if exist "runtime\python.exe" (
    echo [setup] runtime already exists.
    echo         Delete the .\runtime folder first if you want to rebuild it.
    exit /b 0
)

where python >nul 2>nul
if errorlevel 1 (
    echo [setup] A Python with pip is needed once, to install packages into the runtime.
    echo         Install Python 3.10+ first, then run this script again.
    pause
    exit /b 1
)

echo [setup] downloading Python %VER% embeddable ...
curl -L --fail -o "%TEMP%\minxi-python-embed.zip" "https://www.python.org/ftp/python/%VER%/python-%VER%-embed-amd64.zip"
if errorlevel 1 goto fail

echo [setup] extracting ...
mkdir "runtime" 2>nul
tar -xf "%TEMP%\minxi-python-embed.zip" -C "runtime"
if errorlevel 1 (
    powershell -NoProfile -Command "Expand-Archive -Force '%TEMP%\minxi-python-embed.zip' 'runtime'"
)
if not exist "runtime\python.exe" goto fail

REM Let the runtime see .\Lib\site-packages and the project root (for "import minxi").
> "runtime\python313._pth" (
    echo python313.zip
    echo .
    echo Lib/site-packages
    echo ..
    echo import site
)

echo [setup] installing %PKG% ...
mkdir "runtime\Lib\site-packages" 2>nul
python -m pip install --target "%~dp0runtime\Lib\site-packages" --disable-pip-version-check --no-warn-script-location %PKG%
if errorlevel 1 goto fail

del "%TEMP%\minxi-python-embed.zip" 2>nul
echo [setup] done. Double-click minxi.bat to start.
exit /b 0

:fail
echo.
echo [setup] failed. Check the network connection and try again.
pause
exit /b 1
