@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Khong tim thay Python. Vui long cai Python 3.10+ tai https://www.python.org/downloads/
    pause
    exit /b 1
)

echo Dang cai dat thu vien can thiet va PyInstaller...
python -m pip install --upgrade -r requirements.txt pyinstaller
if errorlevel 1 (
    echo Loi khi cai thu vien.
    pause
    exit /b 1
)

echo Dang dong goi Loc Anh AI by Sanstudiodalat.exe...
python build_desktop.py
if errorlevel 1 (
    echo Dong goi that bai.
    pause
    exit /b 1
)

echo.
echo Thanh cong! File .exe nam tai thu muc: dist\
explorer dist
pause
