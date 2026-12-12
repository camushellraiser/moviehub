$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$agentName = 'moviehub_agent_v14.py'
$module = Join-Path $root 'moviehub_autostart.py'
$agent = Join-Path $root $agentName
$task = Get-ScheduledTask -TaskName $taskName
if (!(Test-Path $module) -or !(Test-Path $agent) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*' -or !(Select-String -LiteralPath $agent -SimpleMatch 'from moviehub_autostart import add_verified, queue_result' -Quiet)) {
    throw 'No se encontro la instalacion de MovieHub esperada. No se cambio nada.'
}
$python = (Get-Command python.exe -ErrorAction Stop).Source
$stage = Join-Path $env:TEMP ('MovieHubStart-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-native-start-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    $new = Join-Path $stage 'moviehub_autostart.py'
    Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/camushellraiser/moviehub/0adab95099a29f9a908904893eae7f483a26fb9d/agent/moviehub_autostart.py' -OutFile $new
    if ((Get-FileHash $new -Algorithm SHA256).Hash.ToLowerInvariant() -ne '4ef5d8e94cbaeb79ad13d614e56efa6b129f5570fa88c19bf598a915cad97821') { throw 'No coincide la suma de verificacion.' }
    & $python -m py_compile $new
    if ($LASTEXITCODE -ne 0) { throw 'El modulo no paso la validacion.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    Copy-Item -LiteralPath $module -Destination $backup
    try {
        if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 2
        $running = Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        }
        foreach ($proc in $running) { Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop }
        Copy-Item -LiteralPath $new -Destination $module -Force
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 8
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Copy-Item -LiteralPath (Join-Path $backup 'moviehub_autostart.py') -Destination $module -Force
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub: inicio nativo de BitComet instalado. Las nuevas tareas solicitan iniciar inmediatamente.' -ForegroundColor Green
    Write-Host 'Se conservaron las tareas, los archivos, la configuracion de Synology y las credenciales.'
    Write-Host "Respaldo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
