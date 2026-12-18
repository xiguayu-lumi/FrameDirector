@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  set "PYTHON=.venv\Scripts\python.exe"
) else (
  set "PYTHON=python"
)
if not defined HOST set "HOST=127.0.0.1"
if not defined PORT set "PORT=8000"
"%PYTHON%" -m uvicorn backend.main:app --host "%HOST%" --port "%PORT%"
