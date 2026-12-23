$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/a9a5d5a4ed8434d827d4f61b30022674ea9ab942/agent/'
$files = @{
    'subtitle_quality.py' = 'b305a7d29728cbf6b5ce55f511bbbfc99a45fb694902146b92f87fea47cf9e6e'
    'subtitle_translate.py' = 'ac5cd6fa273f42e7c52853accbf88fb7817f9c49f3d6f13110d883e094e78834'
    'test_subtitle_quality.py' = '4d36a96a406196aa93dced55c5432414e9cb4cd592ddbb221bc49fe9b42315b4'
    'subtitle_job.py' = 'b70d7ee43dcac3b1acf616632ff44c4267fad960839e505a8e334408caf830ea'
    'subtitle_worker.py' = 'e975d62e6fe3aab223109615eb0375b24049127731fdd4496d110ad6100fb15c'
    'moviehub_synology.py' = '0938d157d52a098f0b3ae025908098f716c076eb09caf7b1b45eabfc100f6080'
    'moviehub_plex_backup.py' = '1ffd4dec36d98fa0510d92473bad94ed51bd313caff421e055e25ef36f9246d0'
    'test_plex_backup.py' = '96e924369ca00565443354674c88be329e8fefdee7de0a8995f8340827c2b8de'
}
$dependencies = @{
    'subtitle_fallback.py' = '1550d5f4dc1ad765a404ad553287f299c6706f4d37096c0f4d8c13391a17bd4e'
    'audit_subtitles.py' = '03198d0fadb935ca9b2cdeebfb17a98c48a598023896447a1de520b6c62cbdc3'
    'bitcomet_details.py' = 'f4a6400895e7885bd28ac71738ef8f841d1b50b94f82440641d0a905fda63c0d'
}
$stage = Join-Path $env:TEMP ('MovieHubQuestionRecovery-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-question-recovery-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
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
        & $python -X utf8 -m unittest test_subtitle_quality.py test_plex_backup.py
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallaron. No se cambio nada.' }
    } finally { Pop-Location }
    $installedArchive = Join-Path $root 'moviehub_plex_backup.py'
    if (!(Test-Path -LiteralPath $installedArchive -PathType Leaf) -or
        (Get-FileHash -LiteralPath $installedArchive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files['moviehub_plex_backup.py']) {
        # Check the existing Synology share without changing any media.
        $config = Join-Path $env:USERPROFILE '.moviehub\synology.json'
        $nas = (Get-Content -LiteralPath $config -Raw -Encoding UTF8 | ConvertFrom-Json).nas_root
        if ([string]::IsNullOrWhiteSpace($nas) -or !$nas.StartsWith('\\') -or !(Test-Path -LiteralPath $nas -PathType Container)) {
            throw 'El NAS no esta disponible. No se cambio el agente.'
        }
        $archive = Join-Path $nas 'MovieHub-Respaldo-subtitulos'
        New-Item -ItemType Directory -Path $archive -Force | Out-Null
        $probe = Join-Path $archive ('.moviehub-write-test-' + [guid]::NewGuid() + '.tmp')
        try {
            [IO.File]::WriteAllText($probe, 'MovieHub NAS permission test')
            if ([IO.File]::ReadAllText($probe) -ne 'MovieHub NAS permission test') { throw 'No se pudo verificar el respaldo en el NAS.' }
        } finally { if (Test-Path -LiteralPath $probe -PathType Leaf) { Remove-Item -LiteralPath $probe -Force } }
        Write-Host 'Escritura del respaldo en Synology verificada.'
    } else { Write-Host 'El respaldo Plex existente se conserva. No se requiere verificar de nuevo el NAS.' }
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
    Write-Host 'MovieHub: correccion de preguntas implicitas y recuperacion de dialogos instalada.' -ForegroundColor Green
    Write-Host 'El agente recuperara candidatos previamente rechazados solo si ahora superan todas las validaciones.'
    Write-Host 'Se conservan los dos motores, el respaldo Plex y los checkpoints. No se reinstalan modelos.'
    Write-Host "Respaldo del codigo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
