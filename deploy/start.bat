@echo off
rem ============================================================
rem  NokiaWeb 启动器
rem  作用：先杀掉占用端口的旧进程，再启动服务
rem  用法：双击运行；或  start.bat [端口] [监听地址]
rem  注意：本文件以 GBK(cp936) 编码保存，转成 UTF-8 会导致中文乱码
rem ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0.."

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"
set "HOST=%~2"
if "%HOST%"=="" set "HOST=127.0.0.1"

echo ============================================================
echo   NokiaWeb
echo   端口 %PORT%    监听 %HOST%
echo ============================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 在 PATH 里找不到 python。
    echo        请先安装 Python 3.10 或更高版本，或把 python.exe 所在目录加入 PATH。
    echo.
    pause
    exit /b 1
)

echo [1/3] 清理占用 %PORT% 端口的旧进程 ...
set "KILLED=0"
for /f "tokens=5" %%P in ('netstat -ano ^| findstr "LISTENING" ^| findstr ":%PORT% "') do (
    echo       发现进程 PID %%P，正在终止 ...
    taskkill /F /PID %%P >nul 2>&1
    set "KILLED=1"
)
if "!KILLED!"=="0" echo       端口空闲，无需清理。

echo.
echo [2/3] 等待端口释放 ...
set /a WAIT=0
:WAITLOOP
netstat -ano | findstr "LISTENING" | findstr ":%PORT% " >nul 2>&1
if errorlevel 1 goto PORTOK
set /a WAIT+=1
if !WAIT! GEQ 10 (
    echo       [警告] 等待 10 秒仍被占用，仍尝试启动。
    goto PORTOK
)
ping -n 2 127.0.0.1 >nul
goto WAITLOOP
:PORTOK
echo       端口已就绪。

echo.
echo [3/3] 启动服务 ...
echo.
echo       访问地址： http://%HOST%:%PORT%/
echo       首次使用请在浏览器里填入 DeepSeek API Key
echo       停止服务：在本窗口按 Ctrl+C
echo ============================================================
echo.

python src\app.py --host %HOST% --port %PORT%

echo.
echo ============================================================
echo   服务已退出。若上方有报错信息，请截图保留。
echo ============================================================
pause
