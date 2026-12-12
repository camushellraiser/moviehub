$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$agent = Join-Path $root 'moviehub_agent_v14.py'
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path $agent)) { throw "MovieHub v1.4 not found: $agent" }
$files = @{
    'subtitle_translate.py' = 'e8fdedf77c35a118da601a28ae7c757308a9917b9dfc171daa1ca15ae9a311ad'
    'subtitle_job.py' = 'dc354b500c5e1215d6c44220f012d825301dcdd2b94eeaea14f3fd6684346530'
    'subtitle_worker.py' = 'a6e2da1f794cc1f8b2d7dfe7d79a6d5239a18619e8d583066a9db4d8120b9d2a'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/a84643d18b4daab6ec494f895a807e2e80ba3e05/agent/'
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
    $task = Get-ScheduledTask -TaskName 'MovieHub Agent' -ErrorAction SilentlyContinue
    if ($task) {
        if ($task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') { throw 'Unexpected scheduled task configuration; no changes made.' }
        Stop-ScheduledTask -TaskName 'MovieHub Agent'
    }
    Start-Sleep -Seconds 2
    $running = Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v\d+\.py' }
    if ($running) { throw 'Close the manual MovieHub agent before running the updater again.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files.Keys) { Copy-Item (Join-Path $root $name) $backup }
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
