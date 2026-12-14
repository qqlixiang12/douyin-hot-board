@echo off
chcp 65001 >nul
title 抖音热点看板 · 实时数据服务
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo [错误] 没有找到 python，请先安装 Python 3，或把 python.exe 加入 PATH。
  echo.
  pause
  exit /b 1
)

python douyin_board.py
pause