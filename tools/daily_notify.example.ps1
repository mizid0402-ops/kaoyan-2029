<#
.SYNOPSIS
  EXAMPLE wrapper for settings.notify_script (M52). Copy it to data\personal\ and edit;
  register the copy in kaoyan.workspace.local.yaml. Keep this file ASCII only.

.DESCRIPTION
  The notice sender (contracts/run_notify.md) calls the registered script as
    daily_notify.ps1 --source <source> --date <YYYY-MM-DD> --status <status> --reason <reason>
                     [--log-file <path>]
  with stdin closed, no console window and a 60 second limit. Exit code 0 means "the user was
  told"; any other exit code makes the sender try again on the next trigger, so this script
  must end with an explicit exit (a stray error after the balloon was shown would otherwise
  repeat the same notice every hour).

  This example only shows a Windows balloon from the notification area, using what ships with
  PowerShell 5.1: no module to install, no network, no account. It cannot reach you when you
  are away from the PC; for a phone channel replace the balloon code with your own sender
  (the arguments stay the same). It was not verified on every Windows build: run it once by
  hand before registering it.

  The text shown is only the date, status and reason plus a generic hint. The list of stop
  reasons belongs to ky/daily_run/model.py and is deliberately not copied here.
#>

$source = $null
$date = $null
$status = $null
$reason = $null
$logFile = $null
for ($i = 0; $i -lt $args.Count; $i++) {
    switch ($args[$i]) {
        '--source'   { $source = $args[++$i] }
        '--date'     { $date = $args[++$i] }
        '--status'   { $status = $args[++$i] }
        '--reason'   { $reason = $args[++$i] }
        '--log-file' { $logFile = $args[++$i] }
        default      { Write-Error "unknown argument: $($args[$i])"; exit 2 }
    }
}
if (-not $source -or -not $date -or -not $status -or -not $reason) {
    Write-Error 'usage: daily_notify.ps1 --source S --date D --status T --reason R [--log-file F]'
    exit 2
}

$title = "$source $date : $status"
$hint = 'See staging\daily_run\scheduler.log.' +
    ' If the day was stopped, ky daily-run --retry tries again.'
$text = "$reason`n$hint"
if ($logFile) { $text += "`nDay log: $logFile" }
if ($text.Length -gt 250) { $text = $text.Substring(0, 250) }

# Without this a failing New-Object is a non-terminating error: the catch below is skipped,
# the script exits 0 and the sender records a notice nobody saw (review suggestion 4).
$ErrorActionPreference = 'Stop'
try {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $icon = New-Object System.Windows.Forms.NotifyIcon
    $icon.Icon = [System.Drawing.SystemIcons]::Warning
    $icon.Visible = $true
    $icon.BalloonTipTitle = $title
    $icon.BalloonTipText = $text
    $icon.ShowBalloonTip(15000)
    # The icon must stay alive while the balloon is shown; the balloon stays in the
    # notification center afterwards.
    Start-Sleep -Seconds 16
    $icon.Dispose()
    exit 0
}
catch {
    Write-Error "notice failed: $($_.Exception.Message)"
    exit 1
}
exit 0
