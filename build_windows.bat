@echo off
rem Builds dist\Switchyard\Switchyard.exe (no Python needed to run it).
rem Optional: put ffmpeg.exe, ffprobe.exe and pandoc.exe into a folder named "bin" here first.
setlocal
cd /d "%~dp0"
if not exist .venv ( py -3 -m venv .venv || goto :err )
call .venv\Scripts\activate.bat || goto :err
python -m pip install --upgrade pip || goto :err
python -m pip install -r requirements-build.txt || goto :err
python tools\build_exe.py %* || goto :err
echo.
echo Finished. Start dist\Switchyard\Switchyard.exe
exit /b 0
:err
echo Build failed.
exit /b 1
