@echo off
title 教学排课系统 - 运行中
cd /d "%~dp0"

REM ---- 自动探测带依赖的 Python（不再写死开发机路径）----
REM 优先级：环境变量 TEACH_PY > py 启动器 > 常见固定路径 > PATH 中的 python
set "PY="
if defined TEACH_PY if exist "%TEACH_PY%" set "PY=%TEACH_PY%"

if not defined PY (
  where py >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%E in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "CAND=%%E"
    if defined CAND (
      "%CAND%" -c "import fastapi,uvicorn,sqlmodel" >nul 2>&1
      if not errorlevel 1 set "PY=%CAND%"
    )
  )
)

if not defined PY (
  for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
    "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"
  ) do (
    if not defined PY if exist %%P (
      %%P -c "import fastapi,uvicorn,sqlmodel" >nul 2>&1
      if not errorlevel 1 set "PY=%%P"
    )
  )
)

if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 (
    python -c "import fastapi,uvicorn,sqlmodel" >nul 2>&1
    if not errorlevel 1 set "PY=python"
  )
)

if not defined PY (
  echo [错误] 找不到安装了项目依赖的 Python。
  echo 请先执行：pip install -r requirements.txt
  echo 或用记事本打开本文件，在最上方 set "PY=..." 处指定 python.exe 完整路径。
  echo 也可设置环境变量 TEACH_PY 指向 python.exe。
  pause
  exit /b 1
)

REM ---- 若服务已在运行，直接打开页面 ----
set "OLDPID="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do set "OLDPID=%%p"
if defined OLDPID (
  echo 服务已在运行（进程 %OLDPID%），直接打开页面...
  start "" http://127.0.0.1:8000
  ping -n 3 127.0.0.1 >nul
  exit /b 0
)

echo ==================================================
echo    教学排课系统  启动中...
echo    使用解释器：%PY%
echo    地址：http://127.0.0.1:8000
echo.
echo    注意：这个黑窗口不能关，关掉服务就停了
echo         （钉钉群机器人也会跟着断开）
echo    要停止服务：双击 停止服务.bat
echo ==================================================
echo.
REM 3 秒后自动打开浏览器（独立短任务，失败也不影响服务）
start "" /min cmd /c "%PY% -c \"import time,webbrowser;time.sleep(4);webbrowser.open('http://127.0.0.1:8000')\""
%PY% -m uvicorn main:app --host 127.0.0.1 --port 8000
echo.
echo 服务已停止。按任意键关闭窗口。
pause >nul
