@echo off
rem ============================================================
rem  NokiaWeb Quick Tunnel 启动器
rem  作用：把本机服务临时暴露到公网 HTTPS（Cloudflare 免账号模式）
rem        不需要 Cloudflare 账号，不需要自有域名
rem  前置：先双击 start.bat 把本地服务起起来
rem  用法：tunnel.bat            后台常驻，拿完地址就返回（可以关掉本窗口）
rem        tunnel.bat 8080       指定本地端口
rem        tunnel.bat stop       停掉常驻的隧道
rem  注意：本文件以 GBK(cp936) 编码保存，转成 UTF-8 会导致中文乱码
rem ============================================================
setlocal
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 在 PATH 里找不到 python。
    echo        请先安装 Python 3，或把 python.exe 所在目录加入 PATH，然后重试。
    echo.
    pause
    exit /b 1
)

if /i "%PORT%"=="stop" (
    echo ============================================================
    echo   停止常驻隧道
    echo ============================================================
    echo.
    python "tools\quick_tunnel.py" --stop
    echo.
    pause
    exit /b 0
)

echo ============================================================
echo   NokiaWeb 公网隧道（后台常驻）
echo   本地端口 %PORT%
echo ============================================================
echo.

python "tools\quick_tunnel.py" --port %PORT% --detach
if errorlevel 1 (
    echo.
    echo [失败] 隧道没能起来，详见 data\tunnel.log
    pause
    exit /b 1
)

echo.
echo 提示：本窗口可以直接关掉，隧道在后台继续跑。
echo       停止用  tunnel.bat stop
echo.
pause
