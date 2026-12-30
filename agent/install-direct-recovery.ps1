param([Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Revision)
$ErrorActionPreference='Stop'
$root=Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName='MovieHub Agent'
$entry=Join-Path $root 'moviehub_agent_v14.py'
$task=Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python=(Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*' -or
    !(Select-String -LiteralPath $entry -SimpleMatch 'from moviehub_autostart import add_verified, queue_result' -Quiet)) {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base="https://raw.githubusercontent.com/camushellraiser/moviehub/$Revision/agent/"
$files=@{
    'moviehub_direct.py'='a617a2563add55d42af836295500067589cedb590b0d3d3f4cbeb2b608fa6743'
    'moviehub_nas_guard.py'='824d78b88762ed7397e51877fcb76504f041410ab62aca43d2f154e1b5941d0c'
}
$old=@{
    'moviehub_direct.py'='35b079f3884578f4bfb90b361fa1c451383d106f7a83e9b772985085c10e49bf'
    'moviehub_nas_guard.py'='277f91b6bc9e24943534f78d52b0c7ce676d454077ffaae31d43b2c7c37c8ef0'
}
$test=@{'test_direct_recovery.py'='e4eae5da30f7b6cf060de25d010d565caf1689adf2b261d4677a7e8ed636eb42'}
$observed=@{};$already=$true
foreach ($name in $files.Keys) {
    $p=Join-Path $root $name
    if (!(Test-Path -LiteralPath $p -PathType Leaf)) { throw "Falta $name. No se cambio nada." }
    $actual=(Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $old[$name] -and $actual -ne $files[$name]) { throw "Version no reconocida de $name. No se sobrescribio el agente." }
    $observed[$name]=$actual
    if ($actual -ne $files[$name]) {$already=$false}
}
if ($already -and $task.State -eq 'Running') {
    Write-Host 'MovieHub: recuperacion de enlaces HTTPS ya instalada y agente activo.' -ForegroundColor Green
    return
}
$stage=Join-Path $env:TEMP ('MovieHubDirectRecovery-'+[guid]::NewGuid())
$backup=Join-Path $root ('backup-direct-recovery-'+(Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in @('bitcomet_details.py','moviehub_autostart.py')) {
        $p=Join-Path $root $name
        if (!(Test-Path -LiteralPath $p -PathType Leaf)) { throw "Falta dependencia $name." }
        Copy-Item -LiteralPath $p -Destination $stage
    }
    foreach ($group in @($files,$test)) {
        foreach ($name in $group.Keys) {
            $p=Join-Path $stage $name
            Invoke-WebRequest -UseBasicParsing -Uri ($base+$name) -OutFile $p
            if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $group[$name]) { throw "Checksum incorrecto: $name" }
            & $python -m py_compile $p
            if ($LASTEXITCODE -ne 0) { throw "Validacion Python fallida: $name" }
        }
    }
    & $python -c "import bs4"
    if ($LASTEXITCODE -ne 0) { throw 'Falta BeautifulSoup en Python de HP. No se cambio nada.' }
    Push-Location $stage
    try {
        & $python -X utf8 -m unittest -v test_direct_recovery
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallaron. No se cambio nada.' }
    } finally { Pop-Location }
    foreach ($name in $files.Keys) {
        if ((Get-FileHash -LiteralPath (Join-Path $root $name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $observed[$name]) {
            throw "El modulo $name cambio durante las pruebas. No se sobrescribio el agente."
        }
    }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files.Keys) { Copy-Item -LiteralPath (Join-Path $root $name) -Destination $backup }
    try {
        if ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 3
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }
        foreach ($name in $files.Keys) { Copy-Item -LiteralPath (Join-Path $stage $name) -Destination (Join-Path $root $name) -Force }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        foreach ($name in $files.Keys) { Copy-Item -LiteralPath (Join-Path $backup $name) -Destination (Join-Path $root $name) -Force }
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub actualizado: recupera carpetas HTTPS vacias y distingue HP, NAS y errores de BitComet.' -ForegroundColor Green
    Write-Host 'No se borraron peliculas, subtitulos, carpetas ni tareas de BitComet.'
    Write-Host "Respaldo del codigo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
