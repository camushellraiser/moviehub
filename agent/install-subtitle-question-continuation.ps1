param(
    [string]$Digest = '',
    [int]$Cue = 0,
    [string]$TextB64 = ''
)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE 'OneDrive\Escritorio\DEV\MovieHub'
$taskName = 'MovieHub Agent'
$entry = Join-Path $root 'moviehub_agent_v14.py'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
$python = (Get-Command python.exe -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $entry -PathType Leaf) -or $task.Actions.Arguments -notlike '*moviehub_agent_v14.py*') {
    throw 'No se encontro la instalacion de HP. No se cambio nada.'
}
$fix = ($Digest -ne '' -or $Cue -ne 0 -or $TextB64 -ne '')
if ($fix -and ($Digest -notmatch '^[a-f0-9]{64}$' -or $Cue -lt 1 -or !$TextB64)) { throw 'Correccion incompleta.' }
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/6dd9410f3ad3b139b64603abfba1f8b9fd41573b/agent/'
$files = @{
    'subtitle_quality.py' = 'ec01d2e81e5f156daa1ed4020f70fa05ae18a29698d3f9aa4bd101b0c9b3feb9'
    'subtitle_review_fix.py' = '2e675b243bc3ed69ad018109ddad2b5f8ec3b576990bc380e6b66668031eb3c3'
    'test_subtitle_review_fix.py' = '1589c2f24b15f1f9ef17fb1ec8aaeddd748c883de4034e503b346e413a085a28'
}
$dependencies = @{
    'subtitle_job.py' = '9690e378d4d939e048ace469972ed7701da211e3e2cc58575ca7bfbdf27cef32'
    'subtitle_translate.py' = 'ac5cd6fa273f42e7c52853accbf88fb7817f9c49f3d6f13110d883e094e78834'
    'subtitle_fallback.py' = '1550d5f4dc1ad765a404ad553287f299c6706f4d37096c0f4d8c13391a17bd4e'
}
$old = 'b305a7d29728cbf6b5ce55f511bbbfc99a45fb694902146b92f87fea47cf9e6e'
$quality = Join-Path $root 'subtitle_quality.py'
$actual = (Get-FileHash -LiteralPath $quality -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actual -ne $old -and $actual -ne $files['subtitle_quality.py']) { throw 'Version no reconocida del control de calidad. No se cambio nada.' }
$stage=Join-Path $env:TEMP ('MovieHubQuestion-' + [guid]::NewGuid())
$backup=Join-Path $root ('backup-question-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $stage | Out-Null
try {
    foreach ($name in $dependencies.Keys) {
        $p=Join-Path $root $name
        if (!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $dependencies[$name]) { throw "Dependencia V3 no coincide: $name. No se cambio nada." }
        Copy-Item -LiteralPath $p -Destination $stage
    }
    foreach ($name in $files.Keys) {
        $p=Join-Path $stage $name
        Invoke-WebRequest -UseBasicParsing -Uri ($base+$name) -OutFile $p
        if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]) { throw "Checksum incorrecto: $name" }
        & $python -m py_compile $p
        if ($LASTEXITCODE -ne 0) { throw "Validacion Python fallida: $name" }
    }
    Push-Location $stage
    try {
        & $python -X utf8 -m unittest -q test_subtitle_review_fix
        if ($LASTEXITCODE -ne 0) { throw 'Prueba de reanudacion fallida. No se cambio nada.' }
        & $python -X utf8 -c "from subtitle_quality import reasons; assert not reasons('David, who are you','David, quien eres?'); assert 'extra_question' in reasons('David, who you are','Que es eso?'); assert 'extra_question' in reasons('David, who are you','Quien eres? Y tu?')"
        if ($LASTEXITCODE -ne 0) { throw 'Prueba de sintaxis fallida. No se cambio nada.' }
    } finally { Pop-Location }
    if ((Get-FileHash -LiteralPath $quality -Algorithm SHA256).Hash.ToLowerInvariant() -ne $actual) { throw 'El control de calidad cambio durante las pruebas.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    Copy-Item -LiteralPath $quality -Destination $backup
    if ((Get-FileHash -LiteralPath (Join-Path $backup 'subtitle_quality.py') -Algorithm SHA256).Hash.ToLowerInvariant() -ne $actual) { throw 'Respaldo no verificado.' }
    try {
        if ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') { Stop-ScheduledTask -TaskName $taskName }
        Start-Sleep -Seconds 3
        Get-CimInstance Win32_Process | Where-Object {
            $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -match 'moviehub_agent_v14\.py(?:"|\s|$)'
        } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }
        if ($fix) {
            $work = Join-Path $env:USERPROFILE '.moviehub\subtitle-sync\retranslation'
            & $python -X utf8 (Join-Path $stage 'subtitle_review_fix.py') $work $Digest $Cue $TextB64
            if ($LASTEXITCODE -ne 0) { throw 'No se pudo preparar la correccion exacta. No se tocaron los subtitulos.' }
        }
        Copy-Item -LiteralPath (Join-Path $stage 'subtitle_quality.py') -Destination $quality -Force
        if ((Get-FileHash -LiteralPath $quality -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files['subtitle_quality.py']) { throw 'Copia no verificada.' }
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { throw 'El agente no permanecio activo.' }
    } catch {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Copy-Item -LiteralPath (Join-Path $backup 'subtitle_quality.py') -Destination $quality -Force
        Start-ScheduledTask -TaskName $taskName
        throw
    }
    Write-Host 'MovieHub: control de preguntas actualizado. Agente activo.' -ForegroundColor Green
    if ($fix) { Write-Host 'Correccion preparada. Pulsa Verificar y reparar subtitulos en la pelicula. No se reinicio la traduccion.' -ForegroundColor Green }
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
