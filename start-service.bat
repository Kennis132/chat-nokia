@echo off
rem ============================================================
rem  chat-nokia 常驻启动器
rem  作用：把服务从本窗口解绑，后台常驻运行，关掉窗口也不掉
rem  用法：双击运行；或  start-service.bat [端口] [监听地址]
rem  注意：本文件以 GBK(cp936) 编码保存，转成 UTF-8 会导致中文乱码
rem ============================================================
setlocal
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"
set "HOST=%~2"
if "%HOST%"=="" set "HOST=127.0.0.1"

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 在 PATH 里找不到 python。
    echo        请先安装 Python 3.10 或更高版本，或把 python.exe 所在目录加入 PATH。
    echo.
    pause
    exit /b 1
)

echo ============================================================
echo   chat-nokia 常驻启动
echo   端口 %PORT%    监听 %HOST%
echo ============================================================
echo.

python "%~dp0tools\run_service.py" --host %HOST% --port %PORT% --detach
if errorlevel 1 (
    echo.
    echo [失败] 启动未成功，详见上面提示或 data\service.log
    echo.
    pause
    exit /b 1
)

echo.
echo 服务已在后台运行，本窗口可以直接关闭。
echo   停止：python "%~dp0tools\run_service.py" --stop
echo   日志：data\service.log
echo.
timeout /t 6 >nul
