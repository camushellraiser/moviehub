$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/e39f0db2cd18c56534703d1de084c13fc71b72c7/agent/'
$files = @{
    'subtitle_sync.py' = 'ae09482b6a2b80842df6350e9ba3aba5cff85dbec9ff88685ae80c56d9e8f504'
    'moviehub_subsync.py' = '9ef8f79e29552e814789e11dca1c4a389cd58b64a3b502f8fbec57dbef7d5cd4'
    'task_controls.py' = '9a20ce3ecc50f64e5f7d63fa75cef1d6aaa664bed1344df2e8956207e1259cea'
    'moviehub_synology.py' = 'fb8904f12f40903fdba4b515d9462b023cf44cb638d5a74fb062f847ab37daff'
    'test_subtitle_sync.py' = '91aef85da1650fc76a247edbd4386f8bff1944e4134f42c86fd7fd2083beaf37'
    'test_moviehub_subsync.py' = '5187434c53639bbbd405e396afb4ea4685fc55804bbea27eac12a6edfa7aeb34'
}
$installed = @{
    'task_controls.py' = '4a28d42d961ff40cbbf4e7bc741772ebce5e345bb553ae3fbcfb08e9ae7a04a6'
    'moviehub_synology.py' = '522550273943a3144cc5c3b69a61450b3c2d0ee17d295ad9efbcba6148cad8d1'
}
$stage = Join-Path $env:TEMP ('MovieHubTiming-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-timing-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$existing = @{}
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $installed.Keys) {
        $p = Join-Path $root $name
        if (!(Test-Path -LiteralPath $p -PathType Leaf)) { throw "Falta $name. No se cambio nada." }
        $actual = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $installed[$name] -and $actual -ne $files[$name]) {
            throw "La version instalada de $name no coincide. No se sobrescribio el agente."
        }
    }
    foreach ($name in $files.Keys) {
        $p = Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $p
        if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) {
            throw "Checksum incorrecto: $name"
        }
        & $python -m py_compile $p
        if ($LASTEXITCODE -ne 0) { throw "Validacion fallida: $name" }
    }
    # No model download or paid API: VAD + FFmpeg run locally.
    & $python -m pip install --disable-pip-version-check numpy webrtcvad-wheels imageio-ffmpeg
    if ($LASTEXITCODE -ne 0) { throw 'No se pudieron instalar las dependencias de audio; agente sin cambios.' }
    & $python -X utf8 -c "import numpy,webrtcvad,imageio_ffmpeg;print('Audio local:',imageio_ffmpeg.get_ffmpeg_exe())"
    if ($LASTEXITCODE -ne 0) { throw 'Validacion de audio fallida; agente sin cambios.' }
    Push-Location $stage
    try {
        & $python -X utf8 -m unittest test_subtitle_sync test_moviehub_subsync
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallaron; agente sin cambios.' }
    } finally { Pop-Location }
    New-Item -ItemType Directory -Path $backup | Out-Null
    $modules = @('subtitle_sync.py','moviehub_subsync.py','task_controls.py','moviehub_synology.py')
    foreach ($name in $modules) {
        $p = Join-Path $root $name
        $existing[$name] = Test-Path -LiteralPath $p -PathType Leaf
        if ($existing[$name]) { Copy-Item -LiteralPath $p -Destination $backup }
    }
    try {
        if ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 3
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }
        foreach ($name in $modules) {
            Copy-Item -LiteralPath (Join-Path $stage $name) -Destination (Join-Path $root $name) -Force
        }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        foreach ($name in $modules) {
            $p = Join-Path $root $name
            if ($existing[$name]) { Copy-Item -LiteralPath (Join-Path $backup $name) -Destination $p -Force }
            elseif (Test-Path -LiteralPath $p -PathType Leaf) { Remove-Item -LiteralPath $p -Force }
        }
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub: verificacion de sincronizacion instalada.' -ForegroundColor Green
    Write-Host 'El agente solo verifica automaticamente nuevas peliculas. La correccion requiere solicitud y evidencia suficiente.'
    Write-Host 'No se modificaron peliculas durante la instalacion.'
    Write-Host "Respaldo del codigo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
