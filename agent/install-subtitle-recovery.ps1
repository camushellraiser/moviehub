$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/cf9311e5ba92b03fa05c4cc807f2b6785c945a3f/agent/'
$files = @{
    'subtitle_translate.py' = '28f3bf7971dec452ed4acb4b95c592ed5090ecd3bf6d14edd691f00e0bff4bd7'
    'subtitle_job.py' = '9d472d74e1a6bcecc8de50e6f213358a67e06b6db53b4fc8e37b377306628dca'
    'test_subtitle_quality.py' = '007d3c8ca26ced79a9bc69743f763ab7900f869b7cfe1572609049c40cc34bfd'
}
$dependencies = @{
    'subtitle_quality.py' = 'db32760b7334b501792583297415501e12698d74fc2bd7660ff7d44e9c381cc7'
    'audit_subtitles.py' = '03198d0fadb935ca9b2cdeebfb17a98c48a598023896447a1de520b6c62cbdc3'
}
$stage = Join-Path $env:TEMP ('MovieHubSubtitleRecovery-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-subtitle-recovery-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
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
    Write-Host 'MovieHub: recuperacion de traducciones instalada. Se conservan los dialogos previamente validados.' -ForegroundColor Green
    Write-Host 'El control de calidad sigue activo. Los dialogos rechazados no se publican.'
    Write-Host 'No se modificaron BitComet, el NAS, la Dell, los subtitulos originales ni los checkpoints.'
    Write-Host "Respaldo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
