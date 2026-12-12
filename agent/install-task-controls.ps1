$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$agentName = 'moviehub_agent_v14.py'
$agent = Join-Path $root $agentName
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path $agent)) { throw "MovieHub v1.4 not found: $agent" }
$files = @{
    'task_controls.py' = '1405e7917f10ffd40817b1ce43661340ac37d151b6cfc7c5a7934f94b70d9a18'
    'patch_controls.py' = 'be1d04346edd07ccea7b2d4cb2412fac34f72bc6d5404d14fa096b57e1e10680'
    'bitcomet_details.py' = '06a0ceceb0fee9bbe834fd28f043a48c6705bd323bd1800a816231cdf0e1c7c0'
    'subtitle_worker.py' = '531700c30a5a00639f7f236aadd20ace78ade460d333e55b63003cce1c13e446'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/194a774e759d1bdbfb9d3f6543696c7b5a40c1a8/agent/'
$staging = Join-Path $env:TEMP ('MovieHubControls-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-controls-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$install = @('task_controls.py','bitcomet_details.py','subtitle_worker.py',$agentName)
New-Item -ItemType Directory -Path $staging | Out-Null
try {
    foreach ($name in $files.Keys) {
        $dest = Join-Path $staging $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $dest
        if ((Get-FileHash $dest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum mismatch: $name" }
        & $python -m py_compile $dest
        if ($LASTEXITCODE -ne 0) { throw "Python syntax validation failed: $name" }
    }
    if (!(Test-Path (Join-Path $root 'subtitle_job.py'))) { throw 'Install the previous MovieHub subtitle update first.' }
    Copy-Item $agent (Join-Path $staging $agentName)
    & $python (Join-Path $staging 'patch_controls.py') (Join-Path $staging $agentName)
    if ($LASTEXITCODE -ne 0) { throw 'Agent patch failed; installed files unchanged.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $install) {
        $path = Join-Path $root $name
        if (Test-Path $path) { Copy-Item $path $backup }
    }
    $task = Get-ScheduledTask -TaskName 'MovieHub Agent' -ErrorAction SilentlyContinue
    if (!$task -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
        throw 'Expected MovieHub Agent scheduled task not found; no changes made.'
    }
    if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName 'MovieHub Agent' }
    Start-Sleep -Seconds 2
    $running = Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v(?:12|13|14)\.py(?:"|\s|$)' }
    foreach ($proc in $running) { Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop }
    try {
        foreach ($name in $install) { Copy-Item (Join-Path $staging $name) (Join-Path $root $name) -Force }
        Start-ScheduledTask -TaskName 'MovieHub Agent'
    } catch {
        foreach ($name in $install) {
            $old=Join-Path $backup $name
            if (Test-Path $old) { Copy-Item $old (Join-Path $root $name) -Force }
            elseif (Test-Path (Join-Path $root $name)) { Remove-Item -LiteralPath (Join-Path $root $name) -Force }
        }
        Start-ScheduledTask -TaskName 'MovieHub Agent'
        throw
    }
    Write-Host "MovieHub remote task controls installed. Backup: $backup"
    Write-Host 'No media files or credentials were changed.'
} finally {
    Remove-Item -LiteralPath $staging -Recurse -Force
}
