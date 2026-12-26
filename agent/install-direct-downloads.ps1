$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*' -or
    !(Select-String -LiteralPath $entry -SimpleMatch 'from moviehub_autostart import add_verified, queue_result' -Quiet)) {
    throw 'No se encontro la instalacion esperada de HP. No se cambio nada.'
}
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/0e1524771911cc99ff2f549a58373365de841cda/agent/'
$files = @{
    'subtitle_job.py' = 'bdaa28350edfc71e3647bf4264aedd700cd559a4896edc4a0f3af982e8a655dd'
    'moviehub_retired.py' = 'b08c5c0bb4d13651c95f1c6364e52c8af1e69b3f7d5e49e2783f35d6671fa2ef'
    'bitcomet_details.py' = 'e9ef1197cc3009dad341af19a6c36fbcddda77e70a8f857203fdbfa493ee82eb'
    'moviehub_autostart.py' = 'eb4b39396555645bcbe92d71650b569765bdd3bd0f586f534a3e9d753583e891'
    'moviehub_direct.py' = '35b079f3884578f4bfb90b361fa1c451383d106f7a83e9b772985085c10e49bf'
    'moviehub_nas_guard.py' = '277f91b6bc9e24943534f78d52b0c7ce676d454077ffaae31d43b2c7c37c8ef0'
    'moviehub_history.py' = '49d34de71139f0db341e52000d3aae06a476e3fb7d1b68019845b7c7db718036'
    'moviehub_synology.py' = '190f9482bf42a2b5dd358475fd87d0168da299a66a524c4a1432cf41e390777a'
    'subtitle_worker.py' = '7d840da0142ae4e5f5bc918b784f13bc558592d2f7c4287607be426dd2f0ff2f'
    'task_controls.py' = '29bbd8d20e3e933b6b13e0c0cfbb17d4ceaec8beb072e2e2dba836364e5c0d8d'
}
$tests = @{
    'test_direct_downloads.py' = 'dfc746f53a702d8688fc5dffe2b0a12515a210e8c04e7341e8877b23cc012b2a'
    'test_plex_backup.py' = 'c83807d9eeef48d488d6b4bdc1fd8e13fcfd861167787d0e015e2db63401c14c'
    'test_subtitle_quality.py' = '4d36a96a406196aa93dced55c5432414e9cb4cd592ddbb221bc49fe9b42315b4'
    'test_nas_guard.py' = '10ae47555ac4aa8afd9099a4d013602877cc9005bdb27c25364f4cf3cf2e1c69'
    'patch_nas_guard.py' = 'c7e624109304c6ce0ae3483804cc52c79fc0bb8d9862b5788512dee0eae98599'
}
$dependencies = @{
    'subtitle_quality.py' = 'b305a7d29728cbf6b5ce55f511bbbfc99a45fb694902146b92f87fea47cf9e6e'
    'subtitle_translate.py' = 'ac5cd6fa273f42e7c52853accbf88fb7817f9c49f3d6f13110d883e094e78834'
    'subtitle_fallback.py' = '1550d5f4dc1ad765a404ad553287f299c6706f4d37096c0f4d8c13391a17bd4e'
    'audit_subtitles.py' = '03198d0fadb935ca9b2cdeebfb17a98c48a598023896447a1de520b6c62cbdc3'
    'moviehub_plex_backup.py' = '1ffd4dec36d98fa0510d92473bad94ed51bd313caff421e055e25ef36f9246d0'
}
$stage = Join-Path $env:TEMP ('MovieHubDirect-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-direct-nas-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$existing = @{}
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $dependencies.Keys) {
        $p = Join-Path $root $name
        if (!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $dependencies[$name]) {
            throw "La dependencia no coincide con la ultima version del motor de dialogos: $name. No se cambio nada."
        }
        Copy-Item -LiteralPath $p -Destination $stage
    }
    foreach ($group in @($files,$tests)) {
        foreach ($name in $group.Keys) {
            $p = Join-Path $stage $name
            Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $p
            if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $group[$name]) {
                throw "Checksum incorrecto: $name"
            }
            & $python -m py_compile $p
            if ($LASTEXITCODE -ne 0) { throw "Validacion Python fallida: $name" }
        }
    }
    Push-Location $stage
    try {
        & $python -X utf8 -m unittest test_direct_downloads.py test_nas_guard.py test_plex_backup.py test_subtitle_quality.py
        if ($LASTEXITCODE -ne 0) { throw 'Las pruebas fallaron. No se cambio nada.' }
    } finally { Pop-Location }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files.Keys) {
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
    Write-Host 'MovieHub actualizado: identidad HTTPS, reintentos automaticos, SRT manuales y conciliacion Synology.' -ForegroundColor Green
    Write-Host 'Se conservaron las credenciales, los checkpoints, los modelos y las descargas de BitComet.'
    Write-Host "Respaldo del codigo: $backup"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
