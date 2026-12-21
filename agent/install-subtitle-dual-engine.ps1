$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/f0af46ee852fabd58266f68cefdf255af1b7c3f2/agent/'
$files = @{
    'subtitle_fallback.py' = '1550d5f4dc1ad765a404ad553287f299c6706f4d37096c0f4d8c13391a17bd4e'
    'subtitle_translate.py' = 'c6047a9d6c7c5d361682a94beef61dff4aa05fa96f28a5ffdb11e51bec0ba226'
    'subtitle_job.py' = 'ad4fa0a5de201556192c844ebf7d9e42d15b25110a463046b61f0deca346ddea'
    'subtitle_worker.py' = '0fc556c247b0c9a51ffd3d3cb34e8303c9316ff1604df28ad140a6279be7dd92'
    'test_subtitle_quality.py' = 'd435ee8f0aa006b6a7ac8b01e883cd7d4a4825ca08860c32c73e7a0e05b57f77'
    'subtitle_quality.py' = '7bc8c8df54910816556040bc4a6f34800fad69e241ba0b55d3f44d89420e1fc8'
}
$dependencies = @{
    'audit_subtitles.py' = '03198d0fadb935ca9b2cdeebfb17a98c48a598023896447a1de520b6c62cbdc3'
}
$stage = Join-Path $env:TEMP ('MovieHubSubtitleDualEngine-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-subtitle-dual-engine-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$existing = @{}
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $dependencies.Keys) {
        $p = Join-Path $root $name
        if (!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $dependencies[$name]) {
            throw "El modulo existente no coincide con la version de calidad esperada: $name. No se cambio nada."
        }
        Copy-Item -LiteralPath $p -Destination $stage
    }
    foreach ($name in $files.Keys) {
        $p = Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $p
        if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum incorrecto: $name" }
        & $python -m py_compile $p
        if ($LASTEXITCODE -ne 0) { throw "Validacion Python fallida: $name" }
    }
    Push-Location $stage
    try {
        & $python -X utf8 -m unittest test_subtitle_quality.py
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallaron. No se cambio nada.' }
    } finally { Pop-Location }
    # The original HP agent keeps running during dependency and model setup.
    # This dedicated venv does not change its Python packages or the Dell.
    $fallbackRoot = Join-Path $env:USERPROFILE '.moviehub\translation-fallback\v1'
    $venv = Join-Path $fallbackRoot 'venv'
    $fallbackPython = Join-Path $venv 'Scripts\python.exe'
    $disk = (Get-Item -LiteralPath $env:USERPROFILE).PSDrive
    if (!(Test-Path -LiteralPath $fallbackPython -PathType Leaf) -and $null -ne $disk.Free -and $disk.Free -lt 2500MB) {
        throw 'Se requieren aproximadamente 2.5 GB libres para instalar el motor de respaldo. No se cambio el agente.'
    }
    New-Item -ItemType Directory -Path $fallbackRoot -Force | Out-Null
    if (!(Test-Path -LiteralPath $fallbackPython -PathType Leaf)) {
        Write-Host 'Preparando entorno aislado del traductor local...'
        & $python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear el entorno de respaldo. El agente original sigue activo.' }
    }
    $env:PYTHON_COLORS = '0'
    $env:NO_COLOR = '1'
    & $fallbackPython -X utf8 -c "import importlib.util,sys; sys.exit(0 if all(importlib.util.find_spec(x) is not None for x in ['torch','transformers','sentencepiece','sacremoses','safetensors','huggingface_hub']) else 1)"
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'Instalando las dependencias que falten del entorno aislado...'
        & $fallbackPython -m pip install --disable-pip-version-check --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch>=2.6,<3'
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo instalar PyTorch CPU. El agente original sigue activo.' }
        & $fallbackPython -m pip install --disable-pip-version-check --no-cache-dir --index-url https://pypi.org/simple 'transformers>=4.51,<5' 'sentencepiece>=0.2' sacremoses
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo instalar Marian. El agente original sigue activo.' }
    } else {
        Write-Host 'Dependencias existentes verificadas. No se reinstalaran.'
    }
    Write-Host 'Descargando pesos SafeTensors oficiales (aprox. 312 MB), comprobando SHA256 y ejecutando una traduccion real...'
    $env:HF_HUB_DISABLE_TELEMETRY = '1'
    $env:HF_HUB_DISABLE_XET = '1'
    & $fallbackPython -X utf8 (Join-Path $stage 'subtitle_fallback.py') --setup
    if ($LASTEXITCODE -ne 0) { throw 'El motor de respaldo no supero la prueba real. El agente original sigue activo.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files.Keys) {
        $p = Join-Path $root $name
        $existing[$name] = Test-Path -LiteralPath $p
        if ($existing[$name]) { Copy-Item -LiteralPath $p -Destination $backup }
    }
    try {
        if ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 3
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }
        foreach ($name in $files.Keys) {
            Copy-Item -LiteralPath (Join-Path $stage $name) -Destination (Join-Path $root $name) -Force
        }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        foreach ($name in $files.Keys) {
            $p = Join-Path $root $name
            if ($existing[$name]) { Copy-Item -LiteralPath (Join-Path $backup $name) -Destination $p -Force }
            elseif (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force }
        }
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub: doble motor instalado. Se conservan los dialogos previamente validados.' -ForegroundColor Green
    Write-Host 'NLLB (Dell) + Marian/OPUS-MT local (HP). Solo se publica lo que supera el control de calidad.'
    Write-Host 'No se modificaron BitComet, el NAS, la Dell, los subtitulos originales ni los checkpoints.'
    Write-Host "Respaldo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
