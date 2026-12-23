<#
.SYNOPSIS
  Register (or remove) the Windows scheduled task that runs `ky daily-run` (M47, WP4).

.DESCRIPTION
  Without -Apply this script only PRINTS what it would register and exits; nothing on the
  system changes. With -Apply it registers the task. -Remove unregisters it.

  The task runs as the CURRENT user with LogonType Interactive ("run only when user is
  logged on"): no account password is needed or stored, and it runs inside your session,
  so Credential Manager and the gh keyring behave exactly as when you run the command by
  hand. Cost: it does not run while you are signed out (lock screen and sleep are fine);
  the logon trigger catches up when you sign in.

  The script never asks for, reads, stores or prints a password.

  Run it with the execution policy bypassed for this one script (this machine is
  Restricted):
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\register_daily_task.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\register_daily_task.ps1 -Apply
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\register_daily_task.ps1 -Remove

  Keep this file ASCII only: Windows PowerShell 5.1 reads BOM-less files as ANSI.
#>
param(
    [string]$TaskName = 'KaoyanDailyRun',
    [switch]$Apply,
    [switch]$Replace,
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$userId = "$env:USERDOMAIN\$env:USERNAME"

if ($Remove) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "Removed scheduled task '$TaskName'."
    } else {
        Write-Output "No scheduled task named '$TaskName'; nothing to remove."
    }
    return
}

# pyw has no console window, so an Interactive task does not pop a window every hour
# (a closed window would kill the process tree in the middle of a submit).
$pyw = (Get-Command pyw.exe -ErrorAction SilentlyContinue).Source
if (-not $pyw) { throw 'pyw.exe was not found on PATH (install the Python launcher).' }
$arguments = '-3.12 -m ky daily-run'

$action = New-ScheduledTaskAction -Execute $pyw -Argument $arguments -WorkingDirectory $repoRoot

# Trigger 1: at logon of this user (catch-up after sign-in).
$logon = New-ScheduledTaskTrigger -AtLogOn -User $userId

# Trigger 2: every day from 07:00, repeated hourly for 16h05m so that 23:00 always fires.
# A -Daily trigger cannot take repetition parameters directly, so copy it from a -Once one.
$daily = New-ScheduledTaskTrigger -Daily -At '07:00'
$once = New-ScheduledTaskTrigger -Once -At '07:00' `
    -RepetitionInterval (New-TimeSpan -Hours 1) `
    -RepetitionDuration (New-TimeSpan -Hours 16 -Minutes 5)
$daily.Repetition = $once.Repetition

# Laptop defaults would not start on battery and would stop when switching to battery.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)

$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited

Write-Output '--- Planned scheduled task (nothing is registered unless -Apply is given) ---'
Write-Output "TaskName : $TaskName"
Write-Output "User     : $userId  (LogonType Interactive, RunLevel Limited, no password)"
Write-Output "Execute  : $pyw $arguments"
Write-Output "WorkDir  : $repoRoot"
Write-Output 'Triggers : at logon; daily 07:00, repeat every 1h for 16h05m'
Write-Output 'Settings : StartWhenAvailable, WakeToRun, start/keep running on battery, IgnoreNew, 2h limit'
Write-Output ''
Write-Output 'NOTES'
Write-Output ' - On battery power WakeToRun will NOT wake the computer: the active power plan allows'
Write-Output '   wake timers only when plugged in. This script does not change any power setting.'
Write-Output ' - The task does not run while you are signed out; it catches up at the next logon.'
Write-Output ' - The runner itself only works between 07:00 and 23:15 Singapore time (see'
Write-Output '   contracts/daily_run.md) and writes staging\daily_run\scheduler.log.'

if (-not $Apply) {
    Write-Output ''
    Write-Output 'Dry output only. Re-run with -Apply to register.'
    return
}

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing -and -not $Replace) {
    throw "A task named '$TaskName' already exists. Use -Replace to overwrite it or -Remove first."
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($logon, $daily) `
    -Settings $settings -Principal $principal -Force | Out-Null

# Read back what Windows actually stored; fail loudly if it differs from the plan.
$task = Get-ScheduledTask -TaskName $TaskName
$problems = @()
if ($task.Principal.LogonType -ne 'Interactive') { $problems += "LogonType is $($task.Principal.LogonType)" }
if (-not $task.Settings.WakeToRun) { $problems += 'WakeToRun is off' }
if ($task.Settings.DisallowStartIfOnBatteries) { $problems += 'DisallowStartIfOnBatteries is on' }
if ($task.Settings.StopIfGoingOnBatteries) { $problems += 'StopIfGoingOnBatteries is on' }
$repeat = @($task.Triggers | Where-Object { $_.Repetition.Interval })
if ($repeat.Count -ne 1 -or $repeat[0].Repetition.Interval -ne 'PT1H' -or
    $repeat[0].Repetition.Duration -ne 'PT16H5M') {
    $problems += 'hourly repetition (PT1H for PT16H5M) was not stored as planned'
}
if ($problems.Count) {
    throw ("Registered, but read-back differs from the plan: " + ($problems -join '; '))
}
Write-Output "Registered '$TaskName' and verified: Interactive, WakeToRun, battery settings, hourly repetition."
