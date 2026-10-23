@echo off
chcp 65001 >nul
title SaveMod AutoSender
cd /d "%~dp0"

echo ============================================
echo   SAVEMOD AUTOSENDER - запуск
echo ============================================

if not exist ".env" (
    echo [ОШИБКА] Нет файла .env
    pause
    exit /b 1
)

if not exist "venv" (
    python -m venv venv
)

venv\Scripts\python.exe send.py

pause
