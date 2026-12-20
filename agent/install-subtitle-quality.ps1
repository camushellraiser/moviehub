param([Parameter(Mandatory=$true)][ValidateSet('HP','Dell')][string]$Role)
$ErrorActionPreference = 'Stop'
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/601be42a61204e38b95cd29f6a9803ecbac932d1/agent/'
if ($Role -eq 'HP') {
    $root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
    $taskName = 'MovieHub Agent'
    $entry = Join-Path $root 'moviehub_agent_v14.py'
    $signature = 'moviehub_agent_v14\.py(?:"|\s|$)'
    $python = (Get-Command python.exe -ErrorAction Stop).Source
    $files = @{
        'subtitle_quality.py' = 'db32760b7334b501792583297415501e12698d74fc2bd7660ff7d44e9c381cc7'
        'audit_subtitles.py' = '03198d0fadb935ca9b2cdeebfb17a98c48a598023896447a1de520b6c62cbdc3'
        'test_subtitle_quality.py' = '1c45fe004d39d7ae2fd61ca1aa3494aef9d3ec5c99cc99364c6b5bfb7047beef'
        'subtitle_translate.py' = '0b5efca0b15d3d862db5b7506b4142c73687cf5ae5b4f14ef7f338fd588231df'
        'subtitle_job.py' = '757e7b2f5056e6bb0c27931534008ab46c4ffcf1bae08c448be9c2643ac287cb'
        'subtitle_worker.py' = '769890d8d031ee72458a1a47df1438e16fb40131011829efac60426ef4227407'
        'moviehub_history.py' = 'c65cee8e101925a03b8407e3929e7e7ee4ddb060e2094427c1460e901810c895'
        'moviehub_synology.py' = '87d3c3a3941f228eabce05fa02c0bcd81fc3dc363d5d1b24ecf792d0cc20ff04'
    }
} else {
    $root = Join-Path $env:USERPROFILE 'MovieHubTranslator'
    $taskName = 'MovieHub Translator'
    $entry = Join-Path $root 'translator_server.py'
    $signature = 'translator_server\.py(?:"|\s|$)'
    $python = Join-Path $root '.venv\Scripts\python.exe'
    $files = @{
        'translator_server.py' = '04f4989096e8d3f2dc7c756bb572e679396eccb126e278c27300cae6ce6aa93e'
    }
}
$task = Get-ScheduledTask -TaskName $taskName
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or !(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'No se encontro la instalacion esperada. No se cambio nada.' }
if ($Role -eq 'HP' -and $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') { throw 'Tarea HP no reconocida.' }
if ($Role -eq 'Dell' -and $task.Actions.Arguments -notlike '*run-translator.ps1*') { throw 'Tarea Dell no reconocida.' }
$stage = Join-Path $env:TEMP ('MovieHubQuality-' + [guid]::NewGuid())
$backup = Join-Path $root ('backup-quality-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
$existing = @{}
try {
    foreach ($name in $files.Keys) {
        $dest = Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base + $name) -OutFile $dest
        if ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum incorrecto: $name" }
        & $python -m py_compile $dest
        if ($LASTEXITCODE -ne 0) { throw "Validacion Python fallida: $name" }
    }
    if ($Role -eq 'HP') {
        Push-Location $stage
        try {
            & $python -m unittest test_subtitle_quality.py
            if ($LASTEXITCODE -ne 0) { throw 'Las pruebas de calidad fallaron. No se cambio MovieHub.' }
        } finally { Pop-Location }
    }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files.Keys) {
        $p = Join-Path $root $name
        $existing[$name] = Test-Path -LiteralPath $p
        if ($existing[$name]) { Copy-Item -LiteralPath $p -Destination $backup }
    }
    try {
        if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 3
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match $signature
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }
        foreach ($name in $files.Keys) { Copy-Item -LiteralPath (Join-Path $stage $name) -Destination (Join-Path $root $name) -Force }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El proceso no permanecio activo.' }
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
    Write-Host "MovieHub $Role actualizado. Respaldo: $backup" -ForegroundColor Green
    Write-Host 'Se conservaron credenciales, configuracion, historial y archivos de peliculas.'
    if ($Role -eq 'HP') {
        $desktop = [Environment]::GetFolderPath('Desktop')
        $report = Join-Path $desktop ('MovieHub-Auditoria-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.csv')
        Write-Host 'Iniciando auditoria de subtitulos de solo lectura. Puede tardar varios minutos.'
        & $python (Join-Path $root 'audit_subtitles.py') --output $report
        if ($LASTEXITCODE -ne 0) { Write-Warning 'El agente se actualizo, pero no se completo la auditoria.' }
        else { Write-Host "Envia el CSV: $report" -ForegroundColor Green }
    }
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
