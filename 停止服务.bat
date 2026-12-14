@echo off
title 停止教学排课系统
set "FOUND="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do set "FOUND=%%p"
if not defined FOUND (
  echo 当前没有运行中的服务（8000 端口无监听）。
  echo.
  pause
  exit /b 0
)

echo 正在停止服务（进程 %FOUND%）...
REM 先发温和关闭信号，让 uvicorn 有机会正常收尾（SQLite WAL checkpoint、机器人断连）
taskkill /PID %FOUND% >nul 2>&1

REM 最多等待 8 秒，每 2 秒检查一次端口是否已释放
set "WAIT=0"
:check
ping -n 3 127.0.0.1 >nul
set /a WAIT+=2
netstat -ano | findstr ":8000" | findstr "LISTENING" >nul 2>&1
if errorlevel 1 goto stopped
if %WAIT% LSS 8 goto check

REM 超时仍未退出才强制结束（兜底，可能丢未 checkpoint 的 WAL，故放最后）
echo 进程未在 8 秒内退出，执行强制结束...
taskkill /F /PID %FOUND% >nul 2>&1

:stopped
netstat -ano | findstr ":8000" | findstr "LISTENING" >nul 2>&1
if errorlevel 1 (
  echo 已停止服务。
) else (
  echo 端口仍被占用，请手动结束进程 %FOUND%（任务管理器）。
)
echo.
pause
