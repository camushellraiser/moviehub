$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$agentName = 'moviehub_agent_v14.py'
$entry = Join-Path $root $agentName
$taskName = 'MovieHub Agent'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*' -or !(Select-String -LiteralPath $entry -SimpleMatch 'from moviehub_autostart import add_verified, queue_result' -Quiet)) {
    throw 'No se encontro la instalacion esperada. No se cambio nada.'
}
if (!(Test-Path -LiteralPath (Join-Path $root 'bitcomet_details.py'))) { throw 'Falta el modulo BitComet existente.' }
$config = Join-Path $env:USERPROFILE '.moviehub\synology.json'
if (!(Test-Path -LiteralPath $config)) { throw 'Falta la configuracion de Synology. No se cambio nada.' }
$nas = (Get-Content -LiteralPath $config -Raw -Encoding UTF8 | ConvertFrom-Json).nas_root
if (!$nas -or !(Test-Path -LiteralPath $nas -PathType Container)) { throw 'No se puede leer el NAS desde esta cuenta. No se cambio nada.' }
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/8c197a8b905e7031d056c64585ad174b32bbdebe/agent/'
$files = @{
    'moviehub_nas_guard.py' = '6532dfc7dcdba2b10cdf2be5f94c2ed55b58f4a8e6d0177ec507b36c8e2c607c'
    'moviehub_autostart.py' = 'e200da5c639a8f994e98823cf957026c34cb561fc32b3adf25a5a76c8c69a5ce'
    'patch_nas_guard.py' = 'c7e624109304c6ce0ae3483804cc52c79fc0bb8d9862b5788512dee0eae98599'
    'test_nas_guard.py' = '10ae47555ac4aa8afd9099a4d013602877cc9005bdb27c25364f4cf3cf2e1c69'
}
$stage = Join-Path $env:TEMP ('MovieHubNasGuard-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-nas-guard-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$install = @('moviehub_nas_guard.py','moviehub_autostart.py',$agentName)
$existing = @{}
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $files.Keys) {
        $dest = Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $dest
        if ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum incorrecto: $name" }
        & $python -m py_compile $dest
        if ($LASTEXITCODE -ne 0) { throw "Validacion Python fallida: $name" }
    }
    Push-Location $stage
    try {
        & $python -m unittest test_nas_guard.py
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas de proteccion NAS fallaron. No se cambio nada.' }
    } finally { Pop-Location }
    Copy-Item -LiteralPath $entry -Destination (Join-Path $stage $agentName)
    & $python (Join-Path $stage 'patch_nas_guard.py') (Join-Path $stage $agentName)
    if ($LASTEXITCODE -ne 0) { throw 'La version local del agente no coincide. No se cambio nada.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $install) {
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
        foreach ($name in $install) {
            Copy-Item -LiteralPath (Join-Path $stage $name) -Destination (Join-Path $root $name) -Force
        }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        foreach ($name in $install) {
            $p = Join-Path $root $name
            if ($existing[$name]) { Copy-Item -LiteralPath (Join-Path $backup $name) -Destination $p -Force }
            elseif (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force }
        }
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub: comprobacion de duplicados en NAS instalada.' -ForegroundColor Green
    Write-Host 'La comprobacion NAS es de solo lectura. No se modificaron peliculas, subtitulos, credenciales ni la Dell.'
    Write-Host "Respaldo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
