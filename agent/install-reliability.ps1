$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$agent = Join-Path $root 'moviehub_agent_v14.py'
$taskName = 'MovieHub Agent'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
if (!(Test-Path $agent) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'Expected MovieHub v1.4 scheduled agent not found; no changes made.'
}
if (!(Select-String -Path $agent -SimpleMatch 'from task_controls import process_controls' -Quiet)) {
    throw 'Install the earlier MovieHub remote controls update first.'
}
$python = (Get-Command python.exe -ErrorAction Stop).Source
$files = @{
    'moviehub_health.py' = '8a72195ba67b20ce9d3b156c01c60007ec7e0e8aba447750ea5ad8795d918513'
    'subtitle_worker.py' = '93a5a173a8c43a0adfbe537e6b5cf52032af1f3743740842c384e87169c525a8'
    'task_controls.py' = '3c0a1356e905b54dfeda8f96a8896e4abe5a33affc17625e441ad729456e74f0'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/52ee32671f49c68d23b2fe47ed3069e692668e77/agent/'
$stage = Join-Path $env:TEMP ('MovieHubReliability-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-reliability-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $files.Keys) {
        $dest = Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $dest
        if ((Get-FileHash $dest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum mismatch: $name" }
        & $python -m py_compile $dest
        if ($LASTEXITCODE -ne 0) { throw "Python syntax validation failed: $name" }
    }
    if (!(Test-Path (Join-Path $root 'subtitle_job.py')) -or !(Test-Path (Join-Path $root 'bitcomet_details.py'))) { throw 'Existing subtitle modules missing.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files.Keys) {
        if (Test-Path (Join-Path $root $name)) { Copy-Item (Join-Path $root $name) $backup }
    }
    $stopped = $false
    try {
        if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        $stopped = $true
        Start-Sleep -Seconds 2
        $running = Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        }
        foreach ($proc in $running) { Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop }
        foreach ($name in $files.Keys) { Copy-Item (Join-Path $stage $name) (Join-Path $root $name) -Force }
        Start-ScheduledTask -TaskName $taskName
    } catch {
        if ($stopped) {
            foreach ($name in $files.Keys) {
                $old = Join-Path $backup $name
                $dest = Join-Path $root $name
                if (Test-Path $old) { Copy-Item $old $dest -Force }
                elseif (Test-Path $dest) { Remove-Item -LiteralPath $dest -Force }
            }
            Start-ScheduledTask -TaskName $taskName
        }
        throw
    }
    Write-Host 'MovieHub: recuperacion y monitoreo del traductor actualizados.' -ForegroundColor Green
    Write-Host "Copia de seguridad: $backup"
    Write-Host 'No se modificaron credenciales, traducciones guardadas, tareas de BitComet ni archivos multimedia.'
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
