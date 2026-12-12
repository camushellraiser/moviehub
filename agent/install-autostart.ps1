$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$agentName = 'moviehub_agent_v14.py'
$agent = Join-Path $root $agentName
$taskName = 'MovieHub Agent'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
if (!(Test-Path $agent) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'Expected MovieHub v1.4 agent and scheduled task not found; nothing changed.'
}
$python = (Get-Command python.exe -ErrorAction Stop).Source
$files = @{
    'moviehub_autostart.py' = '4b20d25a7478e9a0bc423c699433d0ab9a5b08e436bf6899ab85e406bb30d1af'
    'patch_autostart.py' = '77b74a4e599b6241ab7564c27d6b223335515fdefb6d920c50e03738c72353b2'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/3e3343b48f6e3c38e5104863008374d4fde11a15/agent/'
$stage = Join-Path $env:TEMP ('MovieHubAutostart-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-autostart-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$install = @('moviehub_autostart.py',$agentName)
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $files.Keys) {
        $dest = Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $dest
        if ((Get-FileHash $dest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum mismatch: $name" }
        & $python -m py_compile $dest
        if ($LASTEXITCODE -ne 0) { throw "Python syntax validation failed: $name" }
    }
    if (!(Test-Path (Join-Path $root 'bitcomet_details.py'))) { throw 'Existing MovieHub support module missing.' }
    Copy-Item $agent (Join-Path $stage $agentName)
    & $python (Join-Path $stage 'patch_autostart.py') (Join-Path $stage $agentName)
    if ($LASTEXITCODE -ne 0) { throw 'Agent version not recognized; installed files unchanged.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $install) {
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
        foreach ($name in $install) { Copy-Item (Join-Path $stage $name) (Join-Path $root $name) -Force }
        Start-ScheduledTask -TaskName $taskName
    } catch {
        if ($stopped) {
            foreach ($name in $install) {
                $old = Join-Path $backup $name
                $dest = Join-Path $root $name
                if (Test-Path $old) { Copy-Item $old $dest -Force }
                elseif (Test-Path $dest) { Remove-Item -LiteralPath $dest -Force }
            }
            Start-ScheduledTask -TaskName $taskName
        }
        throw
    }
    Write-Host 'MovieHub: inicio automatico instalado. Solo afecta nuevas solicitudes.' -ForegroundColor Green
    Write-Host "Copia de seguridad: $backup"
    Write-Host 'El agente se reinicio; BitComet, los archivos, las credenciales y la Dell no se modificaron.'
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
