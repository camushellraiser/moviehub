$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/e24a61e2865f5d540d2a726918e9ef89c6c2bdd4/agent/'
$files = @{
    'subtitle_sync.py' = '256e1d927c997f1fd6417e1b971f64e6aa0fb48ad82c6e98ed826c9d36d6ceb2'
    'test_subtitle_sync.py' = 'ed9c06ce20e839f8de5ae65d197edda0946c20a2fdfa271bf531cf863b88157d'
    'moviehub_subsync.py' = '9ef8f79e29552e814789e11dca1c4a389cd58b64a3b502f8fbec57dbef7d5cd4'
    'test_moviehub_subsync.py' = '5187434c53639bbbd405e396afb4ea4685fc55804bbea27eac12a6edfa7aeb34'
}
$required = @{
    'moviehub_subsync.py' = '9ef8f79e29552e814789e11dca1c4a389cd58b64a3b502f8fbec57dbef7d5cd4'
    'task_controls.py' = '9a20ce3ecc50f64e5f7d63fa75cef1d6aaa664bed1344df2e8956207e1259cea'
    'moviehub_synology.py' = 'fb8904f12f40903fdba4b515d9462b023cf44cb638d5a74fb062f847ab37daff'
}
foreach ($name in $required.Keys) {
    $p = Join-Path $root $name
    if (!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $required[$name]) {
        throw "La version instalada de $name no coincide con V1. No se cambio nada."
    }
}
$module = Join-Path $root 'subtitle_sync.py'
if (!(Test-Path -LiteralPath $module -PathType Leaf)) { throw 'Primero debe estar instalado el analizador V1.' }
$actual = (Get-FileHash -LiteralPath $module -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actual -eq $files['subtitle_sync.py'] -and $task.State -eq 'Running') {
    Write-Host 'MovieHub: analizador detallado V2 ya instalado y agente activo.' -ForegroundColor Green
    return
}
if ($actual -ne 'ae09482b6a2b80842df6350e9ba3aba5cff85dbec9ff88685ae80c56d9e8f504' -and $actual -ne $files['subtitle_sync.py']) {
    throw 'La version instalada de subtitle_sync.py no coincide con V1. No se sobrescribio.'
}
$stage = Join-Path $env:TEMP ('MovieHubTimingV2-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-timing-v2-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $files.Keys) {
        $p = Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $p
        if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum incorrecto: $name" }
        & $python -m py_compile $p
        if ($LASTEXITCODE -ne 0) { throw "Validacion fallida: $name" }
    }
    # Reuse V1 dependencies: no package or model download.
    & $python -X utf8 -c "import numpy,webrtcvad,imageio_ffmpeg; print('Dependencias de audio verificadas')"
    if ($LASTEXITCODE -ne 0) { throw 'Faltan dependencias V1. No se cambio el agente.' }
    Push-Location $stage
    try {
        & $python -X utf8 -m unittest test_subtitle_sync test_moviehub_subsync
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallaron; agente sin cambios.' }
    } finally { Pop-Location }
    if ((Get-FileHash -LiteralPath $module -Algorithm SHA256).Hash.ToLowerInvariant() -ne $actual) {
        throw 'El modulo instalado cambio durante las pruebas. No se sobrescribio.'
    }
    New-Item -ItemType Directory -Path $backup | Out-Null
    $saved = Join-Path $backup 'subtitle_sync.py'
    Copy-Item -LiteralPath $module -Destination $saved
    if ((Get-FileHash -LiteralPath $saved -Algorithm SHA256).Hash.ToLowerInvariant() -ne $actual) { throw 'Respaldo no verificado.' }
    try {
        if ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 3
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }
        Copy-Item -LiteralPath (Join-Path $stage 'subtitle_sync.py') -Destination $module -Force
        if ((Get-FileHash -LiteralPath $module -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files['subtitle_sync.py']) { throw 'Copia no verificada.' }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Copy-Item -LiteralPath $saved -Destination $module -Force
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub: analizador detallado V2 instalado y agente activo.' -ForegroundColor Green
    Write-Host 'Vuelve a verificar las peliculas desde Historial. No se modificaron peliculas.'
    Write-Host "Respaldo del codigo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
