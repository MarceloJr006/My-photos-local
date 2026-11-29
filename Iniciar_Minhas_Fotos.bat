@echo off
title Minhas Fotos - Servidor Local
cd /d "%~dp0"
if exist "MinhasFotos.exe" (
    start "" "MinhasFotos.exe"
    exit /b
)
python -c "import PIL" 2>nul || pip install pillow --quiet
python app.py
pause
