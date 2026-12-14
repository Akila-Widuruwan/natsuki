@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Natsuki - Sinhala Anime Bot

set "PYEXE=C:\Users\Akila Widuruwan\AppData\Local\Programs\Python\Python313\python.exe"
if exist "%PYEXE%" goto run
set "PYEXE=python"

:run
echo Starting Natsuki...
"%PYEXE%" bot.py

echo.
echo Bot stopped. Press any key to close.
pause >nul
