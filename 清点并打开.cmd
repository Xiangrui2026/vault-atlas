@echo off
setlocal
pushd "%~dp0" || exit /b 1
python -X utf8 -B scripts\kb.py inventory --open
if errorlevel 1 (
  echo Atlas could not refresh. Please check the local service.
  pause
  popd
  exit /b 1
)
popd
