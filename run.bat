@echo off
setlocal
if not exist .venv (
    python -m venv .venv
)
call .venv\Scripts\activate.bat
pip install -r requirements.txt
alembic upgrade head
python -m app.cli doctor --offline
start "LeadForge API" cmd /k ".venv\Scripts\python.exe -m app.cli run"
.venv\Scripts\python.exe -m app.cli ui
