$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'MovieHubTranslator'
$python = Join-Path $root '.venv\Scripts\python.exe'
$server = Join-Path $root 'translator_server.py'
if (!(Test-Path $python) -or !(Test-Path $server)) { throw 'Missing translator installation' }
$secret = Read-Host 'Enter existing translator token' -AsSecureString
$secret | ConvertFrom-SecureString | Set-Content (Join-Path $root 'token.dpapi')
$runner = @'
$ErrorActionPreference = 'Continue'
$root = Join-Path $env:USERPROFILE 'MovieHubTranslator'
$s = Get-Content (Join-Path $root 'token.dpapi') | ConvertTo-SecureString
$p = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
try { $env:MOVIEHUB_TRANSLATOR_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($p) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($p) }
Set-Location $root
& (Join-Path $root '.venv\Scripts\python.exe') (Join-Path $root 'translator_server.py') *>> (Join-Path $root 'translator.log')
exit $LASTEXITCODE
'@
$runnerPath = Join-Path $root 'run-translator.ps1'
Set-Content $runnerPath $runner
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -ExecutionPolicy RemoteSigned -File "' + $runnerPath + '"') -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName 'MovieHub Translator' -Action $action -Trigger $trigger -Settings $settings -User $user -RunLevel Limited -Force | Out-Null
Write-Host 'Registered at user logon. Stop the manual server before starting the scheduled task.'
