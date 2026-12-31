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
    'moviehub_nas_guard.py'='33e4764e9dbf5467dba12424cd4fffbe64c6c3b2f10fc6de78848aad76cae0d3'
    'moviehub_autostart.py'='f801a159584d9bc1b6815bf17cccd83095b044a38f9847342348426a8f29be99'
    'moviehub_subsync.py'='c25e9a8288e7e7c8a7e699625a3c176d813d8ab86084d723452822e56287f14f'
}
$old=@{
    'moviehub_direct.py'=@('35b079f3884578f4bfb90b361fa1c451383d106f7a83e9b772985085c10e49bf')
    'moviehub_nas_guard.py'=@('824d78b88762ed7397e51877fcb76504f041410ab62aca43d2f154e1b5941d0c','277f91b6bc9e24943534f78d52b0c7ce676d454077ffaae31d43b2c7c37c8ef0')
    'moviehub_autostart.py'=@('eb4b39396555645bcbe92d71650b569765bdd3bd0f586f534a3e9d753583e891')
    'moviehub_subsync.py'=@('1abff4a5380f3dcd023a7e0eff94e04de202bfce9f32296f2fc45977c9ff787e')
}
$test=@{
    'test_torrent_recovery.py'='c895364546a3e9258eda8b7a5ecdcb72a6b0980d4740d47380cbf0b953072540'
    'test_nas_guard.py'='6851fc0df5ac5fc0f5939fa5da8f92546cb43d84577d15ef5f5932243b052d5e'
    'test_direct_recovery.py'='652280c354f8e1e9bf1590188c2efb7eaf61b1371ac17060b1c0c4d5e204351a'
    'test_subtitle_segmentation.py'='6c35ace0a94d80597b54b8278f655912eb3ed002b512f3bbcc55460a17f78c72'
    'patch_nas_guard.py'='c7e624109304c6ce0ae3483804cc52c79fc0bb8d9862b5788512dee0eae98599'
}
$dependencies=@{
    'bitcomet_details.py'='e9ef1197cc3009dad341af19a6c36fbcddda77e70a8f857203fdbfa493ee82eb'
    'subtitle_sync.py'='256e1d927c997f1fd6417e1b971f64e6aa0fb48ad82c6e98ed826c9d36d6ceb2'
    'subtitle_integrity.py'='2c618972eb5103c13e11263e8850b0cbb015d2e370d72e1ed0ff395d7edb6eaa'
}
$observed=@{};$already=$true
foreach ($name in $files.Keys) {
    $p=Join-Path $root $name
    if (!(Test-Path -LiteralPath $p -PathType Leaf)) { throw "Falta $name. No se cambio nada." }
    $actual=(Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($old[$name] -notcontains $actual -and $actual -ne $files[$name]) { throw "Version no reconocida de $name. No se sobrescribio el agente." }
    $observed[$name]=$actual
    if ($actual -ne $files[$name]) {$already=$false}
}
if ($already -and $task.State -eq 'Running') {
    Write-Host 'MovieHub: recuperacion de torrents y subtitulos originales ya instalada y agente activo.' -ForegroundColor Green
    return
}
$stage=Join-Path $env:TEMP ('MovieHubTorrentRecovery-'+[guid]::NewGuid())
$backup=Join-Path $root ('backup-torrent-recovery-'+(Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $dependencies.Keys) {
        $p=Join-Path $root $name
        if (!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $dependencies[$name]) { throw "Dependencia no reconocida: $name. No se cambio nada." }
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
        & $python -X utf8 -m unittest -v test_torrent_recovery test_nas_guard test_direct_recovery test_subtitle_segmentation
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
    Write-Host 'MovieHub actualizado: recuperacion de descargas canceladas y subtitulos originales sin falsas alarmas de segmentacion.' -ForegroundColor Green
    Write-Host 'No se borraron peliculas, subtitulos, carpetas ni tareas de BitComet.'
    Write-Host "Respaldo del codigo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
