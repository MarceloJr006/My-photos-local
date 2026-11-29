@echo off
title Gerador de MinhasFotos.exe
cd /d "%~dp0"
echo Instalando Pillow e PyInstaller...
pip install pillow pyinstaller
echo.
if exist "vendor" (
    pyinstaller --noconfirm --onefile --name "MinhasFotos" --add-data "index.html;." --add-data "vendor;vendor" app.py
) else (
    pyinstaller --noconfirm --onefile --name "MinhasFotos" --add-data "index.html;." app.py
)
echo.
if exist "dist\MinhasFotos.exe" (
    copy /Y "dist\MinhasFotos.exe" "MinhasFotos.exe" >nul
    echo ========================================================
    echo  SUCESSO! O arquivo MinhasFotos.exe foi criado nesta pasta!
    echo ========================================================
) else (
    echo Falha ao gerar o .exe. Verifique se o Python esta instalado.
)
pause
