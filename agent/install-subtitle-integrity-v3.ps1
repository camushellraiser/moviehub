$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/8584827f9889fcdb4b25dc382ddc8bdbb5e1f227/agent/'
$files = @{
    'subtitle_integrity.py' = '2c618972eb5103c13e11263e8850b0cbb015d2e370d72e1ed0ff395d7edb6eaa'
    'subtitle_job.py' = '9690e378d4d939e048ace469972ed7701da211e3e2cc58575ca7bfbdf27cef32'
    'subtitle_worker.py' = '84657d5eedc80605f3c98f97b2f6165ea56eb06e569c28f79ea84436758bdeb3'
    'moviehub_subsync.py' = '1abff4a5380f3dcd023a7e0eff94e04de202bfce9f32296f2fc45977c9ff787e'
    'moviehub_synology.py' = 'e83232753ea4731bd952357b2495edd18ec9158f32a29884fa365a81fb999805'
    'subtitle_sync.py' = '256e1d927c997f1fd6417e1b971f64e6aa0fb48ad82c6e98ed826c9d36d6ceb2'
    'test_subtitle_integrity.py' = '8559c4e593cdae0827f8beb2d7e4bcbaf287e99f782e9641ac1ff1a7b898288a'
    'test_moviehub_subsync.py' = '5390c5ef68adba848095a56425edfe3ba59a5364fc9e0f8205a78066a5547e96'
    'test_subtitle_sync.py' = 'ed9c06ce20e839f8de5ae65d197edda0946c20a2fdfa271bf531cf863b88157d'
}
$modules = @('subtitle_integrity.py','subtitle_job.py','subtitle_worker.py','moviehub_subsync.py','moviehub_synology.py','subtitle_sync.py')
$previous = @{
    'subtitle_job.py' = @('bdaa28350edfc71e3647bf4264aedd700cd559a4896edc4a0f3af982e8a655dd','b70d7ee43dcac3b1acf616632ff44c4267fad960839e505a8e334408caf830ea')
    'subtitle_worker.py' = @('f80e79ae4ab69ab5af60a07498f7d8f60e0916e4dc95b4abea94cbabfe7017bf','e975d62e6fe3aab223109615eb0375b24049127731fdd4496d110ad6100fb15c')
    'moviehub_subsync.py' = @('9ef8f79e29552e814789e11dca1c4a389cd58b64a3b502f8fbec57dbef7d5cd4')
    'moviehub_synology.py' = @('fb8904f12f40903fdba4b515d9462b023cf44cb638d5a74fb062f847ab37daff')
    'subtitle_sync.py' = @('ae09482b6a2b80842df6350e9ba3aba5cff85dbec9ff88685ae80c56d9e8f504','256e1d927c997f1fd6417e1b971f64e6aa0fb48ad82c6e98ed826c9d36d6ceb2')
}
$dependencies = @{
    'subtitle_quality.py' = 'b305a7d29728cbf6b5ce55f511bbbfc99a45fb694902146b92f87fea47cf9e6e'
    'subtitle_translate.py' = 'ac5cd6fa273f42e7c52853accbf88fb7817f9c49f3d6f13110d883e094e78834'
    'subtitle_fallback.py' = '1550d5f4dc1ad765a404ad553287f299c6706f4d37096c0f4d8c13391a17bd4e'
    'moviehub_plex_backup.py' = '1ffd4dec36d98fa0510d92473bad94ed51bd313caff421e055e25ef36f9246d0'
}
$observed=@{}; $already=$true
foreach ($name in $modules) {
    $p=Join-Path $root $name
    if (!(Test-Path -LiteralPath $p -PathType Leaf)) {
        if ($name -ne 'subtitle_integrity.py') { throw "Falta $name. Instala primero el analizador V1. No se cambio nada." }
        $observed[$name]=$null; $already=$false; continue
    }
    $actual=(Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $files[$name] -and $previous[$name] -notcontains $actual) { throw "Version no reconocida de $name. No se sobrescribio el agente." }
    $observed[$name]=$actual
    if ($actual -ne $files[$name]) { $already=$false }
}
if ($already -and $task.State -eq 'Running') {
    Write-Host 'MovieHub V3 ya instalado y agente activo.' -ForegroundColor Green
    return
}
$stage=Join-Path $env:TEMP ('MovieHubIntegrityV3-' + [guid]::NewGuid())
$backup=Join-Path $root ('backup-integrity-v3-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $dependencies.Keys) {
        $p=Join-Path $root $name
        if (!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $dependencies[$name]) { throw "Dependencia existente no coincide: $name. No se cambio nada." }
        Copy-Item -LiteralPath $p -Destination $stage
    }
    foreach ($name in $files.Keys) {
        $p=Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base+$name) -OutFile $p
        if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum incorrecto: $name" }
        & $python -m py_compile $p
        if ($LASTEXITCODE -ne 0) { throw "Validacion Python fallida: $name" }
    }
    & $python -X utf8 -c "import numpy,webrtcvad,imageio_ffmpeg; print('Dependencias existentes verificadas')"
    if ($LASTEXITCODE -ne 0) { throw 'Dependencias V1 no disponibles. No se cambio nada.' }
    Push-Location $stage
    try {
        & $python -X utf8 -m unittest test_subtitle_integrity test_moviehub_subsync test_subtitle_sync
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallaron. No se cambio el agente.' }
    } finally { Pop-Location }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $modules) {
        $p=Join-Path $root $name
        if ($null -ne $observed[$name]) {
            if (!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $observed[$name]) { throw "El modulo cambio durante las pruebas: $name" }
            Copy-Item -LiteralPath $p -Destination $backup
            if ((Get-FileHash -LiteralPath (Join-Path $backup $name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $observed[$name]) { throw "Respaldo no verificado: $name" }
        } elseif (Test-Path -LiteralPath $p) { throw "Aparecio un archivo inesperado: $name" }
    }
    try {
        if ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 3
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }
        foreach ($name in $modules) {
            $p=Join-Path $root $name
            Copy-Item -LiteralPath (Join-Path $stage $name) -Destination $p -Force
            if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Copia no verificada: $name" }
        }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        foreach ($name in $modules) {
            $p=Join-Path $root $name
            if ($null -ne $observed[$name]) { Copy-Item -LiteralPath (Join-Path $backup $name) -Destination $p -Force }
            elseif (Test-Path -LiteralPath $p -PathType Leaf) { Remove-Item -LiteralPath $p -Force }
        }
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub: control de integridad V3 instalado y agente activo.' -ForegroundColor Green
    Write-Host 'Abre Historial y selecciona Verificar y reparar subtitulos. No se modificaron peliculas durante la instalacion.'
    Write-Host "Respaldo del agente: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
