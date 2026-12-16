@echo off
REM mx_anime_tool launcher
REM   double-click        -> start GUI (bundled runtime, no console window)
REM   minxi.bat <command> -> run CLI, e.g. minxi.bat rename scan . -r
REM The bundled runtime lives in .\runtime and does not depend on the system Python.
setlocal
cd /d "%~dp0"
set "PYTHONNOUSERSITE=1"

set "PY=%~dp0runtime\python.exe"
set "PYW=%~dp0runtime\pythonw.exe"
if exist "%PY%" goto ready

REM fallback: bundled runtime missing, use whatever python is on PATH
set "PY="
for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
if not defined PY (
    echo [minxi] Python runtime not found.
    echo         Expected: %~dp0runtime\python.exe
    echo.
    pause
    exit /b 1
)
for %%D in ("%PY%") do set "PYW=%%~dpDpythonw.exe"

:ready
if not "%~1"=="" goto cli

if not exist "%PYW%" goto console

start "" "%PYW%" -m minxi
exit /b 0

:console
"%PY%" -m minxi
exit /b %errorlevel%

:cli
"%PY%" -m minxi %*
set "rc=%errorlevel%"
if not "%rc%"=="0" echo [minxi] exit code %rc%
exit /b %rc%
