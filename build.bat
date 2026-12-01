@echo off
rem Baut dist\TaskbarRadio.exe (eine einzelne Datei, ohne Konsolenfenster).
cd /d "%~dp0"

echo [1/2] Icon erzeugen ...
python make_icon.py || goto :fehler

echo [2/2] EXE bauen ...
python -m PyInstaller --noconfirm --clean ^
  --onefile ^
  --windowed ^
  --name TaskbarRadio ^
  --icon assets\radio.ico ^
  --hidden-import vlc ^
  --hidden-import pypresence ^
  --exclude-module yt_dlp ^
  --exclude-module numpy ^
  --exclude-module tkinter ^
  --exclude-module matplotlib ^
  --exclude-module scipy ^
  --exclude-module pandas ^
  --exclude-module PyQt5 ^
  --exclude-module PySide2 ^
  --exclude-module IPython ^
  --exclude-module pytest ^
  radio_taskbar.py || goto :fehler

echo.
echo Fertig: %~dp0dist\TaskbarRadio.exe
echo Die Senderliste ist anfangs leer - stations.json entsteht neben der EXE,
echo sobald der erste Sender hinzugefuegt wird.
goto :ende

:fehler
echo.
echo Build fehlgeschlagen.
exit /b 1

:ende
