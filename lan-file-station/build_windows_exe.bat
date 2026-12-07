@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Please run setup.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install pyinstaller
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed --name LANTransfer --add-data "web;web" --hidden-import pystray._win32 --hidden-import qrcode.image.pil lan_transfer.pyw
if errorlevel 1 goto fail
echo Build complete: dist\LANTransfer.exe
pause
exit /b 0
:fail
echo Build failed.
pause
exit /b 1
