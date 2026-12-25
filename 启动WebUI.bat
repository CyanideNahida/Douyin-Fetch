@echo off
cd /d "%~dp0"
title 抖音下载器 WebUI

set "PY=python"
where python >nul 2>nul
if errorlevel 1 (
  where py >nul 2>nul
  if errorlevel 1 (
    echo.
    echo  没找到 Python。先装 Python 3.9+ 并勾选 Add to PATH，
    echo  或者直接用原来的命令行版本：抖音下载器.bat
    echo.
    pause
    exit /b 1
  )
  set "PY=py -3"
)

echo 正在启动抖音下载器网页版，浏览器会自动打开…
echo 关掉这个黑窗口就会停止服务。
echo.
%PY% webui.py %*

echo.
echo 程序已退出。
pause
