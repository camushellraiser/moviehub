param([string]$NasRoot = '')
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
    'moviehub_autostart.py' = 'a4c3bd96ec66d8a8c03b53fea09d78acf3df73285ac802a058584a1097218190'
    'moviehub_synology.py' = '85fab8f8735f4390db1bba8425545d99dc86e092b693cffaf48c3198e4030ee7'
    'task_controls.py' = '3c4e8a247fd9fe4f72a627a2caf9fba2920db96d116dcf7b45bdcd21efbb68c8'
    'patch_autostart.py' = '77b74a4e599b6241ab7564c27d6b223335515fdefb6d920c50e03738c72353b2'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/4604a82d91775cf348b3de6274b4c957b4df5557/agent/'
$stage = Join-Path $env:TEMP ('MovieHubAutostart-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-autostart-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$install = @('moviehub_autostart.py','moviehub_synology.py','task_controls.py',$agentName)
$configDir = Join-Path $env:USERPROFILE '.moviehub'
$config = Join-Path $configDir 'synology.json'
if (!$NasRoot -and !(Test-Path $config)) {
    $NasRoot = Read-Host 'Ruta de red de Peliculas en el NAS (ej. \\NAS\Peliculas); Enter para configurar despues'
}
$nasValid = $false
if ($NasRoot) {
    $NasRoot = $NasRoot.Trim().TrimEnd('\')
    if ($NasRoot -notmatch '^\\\\[^\\]+\\[^\\]+(?:\\.*)?$') { Write-Warning 'Ruta no valida. Se instalara el inicio automatico; NAS pendiente.' }
    elseif (!(Test-Path -LiteralPath $NasRoot -PathType Container)) { Write-Warning 'El NAS no es accesible con este usuario. Se instalara el inicio automatico; NAS pendiente.' }
    else { $nasValid = $true }
}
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
    if (!(Test-Path (Join-Path $root 'moviehub_history.py'))) { throw 'Existing MovieHub history module missing.' }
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
        Start-Sleep -Seconds 8
        $current = Get-ScheduledTask -TaskName $taskName
        if ($current.State -ne 'Running') { throw 'El agente no permanecio activo; se restaurara la version anterior.' }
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
    if ($nasValid) {
        New-Item -ItemType Directory -Path $configDir -Force | Out-Null
        @{ nas_root = $NasRoot } | ConvertTo-Json | Set-Content -LiteralPath $config -Encoding UTF8
    }
    Write-Host 'MovieHub: inicio automatico y archivado de tareas completadas instalados. Los archivos se conservan.' -ForegroundColor Green
    if (Test-Path $config) { Write-Host 'Monitor Synology configurado. Ejecuta synology.sql en Supabase si aun no lo hiciste.' -ForegroundColor Green }
    else { Write-Warning 'Monitor Synology instalado; falta configurar la ruta del NAS.' }
    Write-Host "Copia de seguridad: $backup"
    Write-Host 'El agente se reinicio; BitComet, los archivos, las credenciales y la Dell no se modificaron.'
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
