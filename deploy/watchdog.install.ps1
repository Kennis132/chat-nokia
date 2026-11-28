# NokiaWeb 看门狗安装脚本（目标机跑一次）
# 注册计划任务 NokiaWebWatchdog：
#   - 每 1 分钟跑一遍 deploy\watchdog.ps1（服务死了自动拉活）
#   - 系统启动时也触发（配合 S4U：不用登录桌面服务就能起来）
# 幂等：-Force 覆盖已有同名任务，重复执行安全。
# 若报"拒绝访问"：当前 shell 无管理员权限，用管理员 PowerShell 重跑本脚本，
# 或接受自动降级（仅登录后有效的普通任务，开机自启退回 Startup 快捷方式）。
# 注意：全脚本单行命令，不用反引号续行。

$ErrorActionPreference = "Stop"

$base = "C:\Users\user\.openclaw\workspace_kei\nokiaweb"
$ps   = Join-Path $base "deploy\watchdog.ps1"

if (-not (Test-Path $ps)) { throw "watchdog.ps1 not found: $ps" }

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File $ps"
$tMinute = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 3650)
$tBoot = New-ScheduledTaskTrigger -AtStartup
$setting = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

# 优先 S4U：以本用户身份、免密码、不登录桌面也能跑（开机即可拉起服务）
try {
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited
    Register-ScheduledTask -TaskName "NokiaWebWatchdog" -Action $action -Trigger $tMinute,$tBoot -Settings $setting -Principal $principal -Force | Out-Null
    Write-Output "registered: NokiaWebWatchdog (S4U as $env:USERNAME, every 1 min + at startup)"
} catch {
    Write-Output "S4U register failed: $($_.Exception.Message)"
    Write-Output "fallback: interactive task, every 1 min, runs only while logged on"
    Register-ScheduledTask -TaskName "NokiaWebWatchdog" -Action $action -Trigger $tMinute -Settings $setting -Force | Out-Null
    Write-Output "registered: NokiaWebWatchdog (interactive, every 1 min)"
}
