@echo off
chcp 65001 >nul
title SaveMod Bot
cd /d "%~dp0"

echo ============================================
echo   SAVEMOD BOT - запуск
echo ============================================

if not exist ".env" (
    echo [ОШИБКА] Нет файла .env - скопируй .env.example и заполни
    pause
    exit /b 1
)

if not exist "venv" (
    echo [1/2] Создаю виртуальное окружение...
    python -m venv venv
)

echo [2/2] Запускаю бота...
venv\Scripts\python.exe savemod_bot.py

pause
