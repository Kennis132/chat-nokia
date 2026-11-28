' NokiaWeb autostart launcher (Windows)
' 由 Startup 快捷方式在登录时调用：登录后立刻跑一遍看门狗，让服务马上就绪，
' 不必等计划任务的下一个分钟刻度。真正的常保活由计划任务 NokiaWebWatchdog
' 负责（每分钟一查，见 deploy/watchdog.ps1 / watchdog.install.ps1）。
' 之所以不用 pythonw.exe：pythonw 下 sys.stderr 为 None，
' http.server 记录请求日志时会抛 AttributeError，导致每个请求被直接断开。
' 统一走 watchdog.ps1 还有一个好处：服务 stderr 会落到 data\service.log，
' 崩溃时 traceback 不再随隐藏控制台消失。

Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "C:\Users\user\.openclaw\workspace_kei\nokiaweb"
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""C:\Users\user\.openclaw\workspace_kei\nokiaweb\deploy\watchdog.ps1""", 0, False
