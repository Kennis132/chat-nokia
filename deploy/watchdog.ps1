# NokiaWeb 看门狗（Windows）
# 由计划任务 NokiaWebWatchdog 每分钟调用；登录自启(autostart.vbs)也走这里。
#
# 职责：
#   1. 检查 3585 端口是否在监听；没在听就把服务拉起来。
#   2. 服务的 stderr/stdout 追加落到 data\service.log —— 崩溃时 traceback
#      不再随隐藏控制台消失（旧 vbs 直接启动的固有缺陷）。
#
# 边界：
#   只管"进程死了"。端口在听但服务假死挂起，这里查不出来，也不会去杀
#   （http.server 处理慢请求时并发探测会造成误杀，得不偿失）。
#
# 幂等：端口已在听且属主是 python，则什么都不做。

$ErrorActionPreference = "SilentlyContinue"

$base   = "C:\Users\user\.openclaw\workspace_kei\nokiaweb"
$py     = "C:\Users\user\AppData\Local\Programs\Python\Python313-32\python.exe"
$wdLog  = Join-Path $base "data\watchdog.log"
$svcLog = Join-Path $base "data\service.log"
$port   = 3585

function Write-WdLog([string]$msg) {
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Add-Content -Path $wdLog -Value "[$ts] $msg" -Encoding UTF8
    # 看门狗日志防膨胀：超 1MB 滚动留一份 .old
    $fi = Get-Item $wdLog -ErrorAction SilentlyContinue
    if ($fi -and $fi.Length -gt 1MB) {
        Move-Item -Path $fi.FullName -Destination ($wdLog + ".old") -Force
    }
}

# 服务日志超 5MB 滚动一份（挑"没进程在写"的时机，失败就等下轮再滚）
$si = Get-Item $svcLog -ErrorAction SilentlyContinue
if ($si -and $si.Length -gt 5MB -and -not (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
    Move-Item -Path $si.FullName -Destination ($svcLog + ".old") -Force
    Write-WdLog "service.log >5MB -> rotated to service.log.old"
}

# --- 存活检查 ---
$conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($conn) {
    $owner = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
    if ($owner -and $owner.ProcessName -ne "python") {
        Write-WdLog ("port {0} occupied by {1} (pid {2}) -- not python, NOT touching" -f $port, $owner.ProcessName, $conn.OwningProcess)
    }
    exit 0
}

# --- 拉起 ---
Write-WdLog "port $port down -> starting service"
# 路径均无空格，cmd 行不需要引号；>> 追加写日志，2>&1 合并 stderr
Start-Process -FilePath "cmd.exe" `
    -ArgumentList "/c $py src\app.py --host 0.0.0.0 --port $port >> $svcLog 2>&1" `
    -WorkingDirectory $base -WindowStyle Hidden

Start-Sleep -Seconds 3
$conn2 = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($conn2) {
    Write-WdLog "service is up (pid $($conn2.OwningProcess))"
} else {
    Write-WdLog "service FAILED to come up within 3s -- see $svcLog"
}
exit 0
