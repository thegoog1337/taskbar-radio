@echo off
rem Startet den Taskleisten-Button aus dem Quellcode, ohne Konsolenfenster.
rem Fertige EXE: dist\TaskbarRadio.exe  -  neu bauen mit build.bat
cd /d "%~dp0"
start "" pythonw.exe "%~dp0radio_taskbar.py"
