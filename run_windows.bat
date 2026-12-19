@echo off
rem Runs the desktop app from source (needs Python 3.10+ with Tk, which the python.org installer includes).
cd /d "%~dp0"
if not exist .venv ( py -3 -m venv .venv && call .venv\Scripts\activate.bat && python -m pip install -r requirements.txt ) else ( call .venv\Scripts\activate.bat )
start "" pythonw switchyard.pyw
