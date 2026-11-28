@echo off
rem ============================================================
rem  NokiaWeb Quick Tunnel 启动器
rem  作用：把本机服务临时暴露到公网 HTTPS（Cloudflare 免账号模式）
rem        不需要 Cloudflare 账号，不需要自有域名
rem  前置：先双击 start.bat 把本地服务起起来
rem  用法：双击运行；或  tunnel.bat [端口]
rem  注意：本文件以 GBK(cp936) 编码保存，转成 UTF-8 会导致中文乱码
rem ============================================================
setlocal
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"

echo ============================================================
echo   NokiaWeb 公网隧道
echo   本地端口 %PORT%
echo ============================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 在 PATH 里找不到 python。
    echo        请先安装 Python 3，或把 python.exe 所在目录加入 PATH，然后重试。
    echo.
    pause
    exit /b 1
)

python "tools\quick_tunnel.py" --port %PORT%

echo.
echo ============================================================
echo   隧道已退出。
echo   公网地址随隧道一起失效，下次启动会分配新地址。
echo ============================================================
pause
