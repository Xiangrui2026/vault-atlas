@echo off
setlocal
pushd "%~dp0" || exit /b 1
python -X utf8 -B scripts\kb.py open
if errorlevel 1 pause
popd
