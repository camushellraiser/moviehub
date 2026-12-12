$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$agent = Join-Path $root 'moviehub_agent_v14.py'
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path $agent)) { throw "MovieHub v1.4 not found: $agent" }
$files = @{
    'bitcomet_details.py' = '57a69b08b55a9503c364de6ab76b363bd89a5e5cd0310f39f6bbaa960501c1e4'
    'subtitle_translate.py' = 'e8fdedf77c35a118da601a28ae7c757308a9917b9dfc171daa1ca15ae9a311ad'
    'subtitle_job.py' = '85d6fef5cc141cdd7215f72a5a510f3a76ece6cd4e1397c2b6db86c8f49fa232'
    'subtitle_worker.py' = 'a9266d67ce9b31c26bfb8447810ad1b468f95749eb9e5fc1c587fb5334203a7b'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/e82c382435ba43287966d62ebc5820abf302f820/agent/'
$staging = Join-Path $env:TEMP ('MovieHubUpdate-' + [guid]::NewGuid().ToString())
$backup = Join-Path $root ('backup-subtitles-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $staging | Out-Null
try {
    foreach ($name in $files.Keys) {
        if (!(Test-Path (Join-Path $root $name))) { throw "Missing installed module: $name" }
        $dest = Join-Path $staging $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $dest
        if ((Get-FileHash $dest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum mismatch: $name" }
        & $python -m py_compile $dest
        if ($LASTEXITCODE -ne 0) { throw "Python syntax validation failed: $name" }
    }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files.Keys) { Copy-Item (Join-Path $root $name) $backup }
    $task = Get-ScheduledTask -TaskName 'MovieHub Agent' -ErrorAction SilentlyContinue
    if ($task) {
        if ($task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') { throw 'Unexpected scheduled task configuration; no changes made.' }
        if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName 'MovieHub Agent' }
    }
    Start-Sleep -Seconds 2
    $running = Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v(?:12|13|14)\.py(?:"|\s|$)' }
    # Stop only Python processes running a known MovieHub agent script.
    foreach ($proc in $running) { Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop }
    Start-Sleep -Seconds 2
    try {
        foreach ($name in $files.Keys) { Copy-Item (Join-Path $staging $name) (Join-Path $root $name) -Force }
        if (!$task) {
            $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
            $action = New-ScheduledTaskAction -Execute $python -Argument ('"' + $agent + '"') -WorkingDirectory $root
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
            $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -StartWhenAvailable
            Register-ScheduledTask -TaskName 'MovieHub Agent' -Action $action -Trigger $trigger -Settings $settings -User $user -RunLevel Limited | Out-Null
        }
        Start-ScheduledTask -TaskName 'MovieHub Agent'
    } catch {
        foreach ($name in $files.Keys) { Copy-Item (Join-Path $backup $name) (Join-Path $root $name) -Force }
        if ($task) { Start-ScheduledTask -TaskName 'MovieHub Agent' }
        throw
    }
    Write-Host "MovieHub subtitle modules updated. Backup: $backup"
    Write-Host 'No credentials, subtitles or video files were changed.'
} finally {
    Remove-Item -LiteralPath $staging -Recurse -Force
}
