# register_epicentr_market_publish_task.ps1 - registers the local scheduled task PlutusToys_EpicentrMarketPublish (idempotent).
#   PlutusToys_EpicentrMarketPublish   weekly Sunday 09:00 - epicentr_market_publish.py : publishes epicentr_market/epicentr_market_price.json
#       (competitor min prices from the weekly Crawl 03:00 + Match 08:00 tasks) to the public branch epicentr-market-data; the VPS feed
#       generator reads it from there. Without this step the market data goes stale ~21 days after the last publish and every price falls
#       back to the "no competitor" formula. Publish refuses empty/broken/too-small input (previous branch version stays).
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File deploy\register_epicentr_market_publish_task.ps1 [-DryRun]
# Same style as the other PlutusToys_* tasks (current user, Interactive, StartWhenAvailable). Nothing here touches ~/.claude or the VPS.
param([switch]$DryRun)

$ErrorActionPreference = 'Stop'
$hidden = 'C:\Users\smach\run_hidden.vbs'
$repo   = 'C:\Users\smach\rozetka_agent'
foreach ($f in @($hidden, "$repo\epicentr_market_publish.py")) {
    if (-not (Test-Path -LiteralPath $f)) { throw "missing file: $f" }
}
$name = 'PlutusToys_EpicentrMarketPublish'
$args = "`"$hidden`" `"$repo\epicentr_market_publish.py`""
if ($DryRun) { Write-Output "[dry-run] $name -> wscript.exe $args [weekly Sunday 09:00]"; exit 0 }
$existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
$enabled = if ($existing) { $existing.State -ne 'Disabled' } else { $true }   # re-run does not change owner's Enabled/Disabled choice
$action    = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument $args -WorkingDirectory $repo
$trigger   = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At '09:00'
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$task = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings
if (-not $enabled) { $task.Settings.Enabled = $false }
Register-ScheduledTask -TaskName $name -InputObject $task -Force | Out-Null
Write-Output "[ok] $name registered [$(if ($enabled) { 'ENABLED' } else { 'DISABLED' })]"
