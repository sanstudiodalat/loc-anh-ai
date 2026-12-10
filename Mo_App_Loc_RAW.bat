@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Khong tim thay Python. Vui long cai Python 3.10+ tai https://www.python.org/downloads/
    pause
    exit /b 1
)

python -c "import PIL, numpy" >nul 2>nul
if errorlevel 1 (
    echo Dang cai dat thu vien can thiet (Pillow, NumPy) lan dau...
    python -m pip install --upgrade -r requirements.txt
)

python server.py
pause
