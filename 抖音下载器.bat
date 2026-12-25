@echo off
cd /d "%~dp0"
title 抖音下载器

echo ============================================
echo   抖音下载器  粘贴链接回车，直接输入 q 退出
echo ============================================
echo.

python dy_downloader.py %*

echo.
pause
