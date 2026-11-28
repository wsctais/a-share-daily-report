@echo off
chcp 65001 >nul
cd /d %~dp0
python report.py
echo.
echo 生成完毕，正在打开网页看板...
start "" "%~dp0public\index.html"
pause
