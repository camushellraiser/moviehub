# Run from the existing MovieHub agent directory.
$ErrorActionPreference = 'Stop'
$base = 'https://raw.githubusercontent.com/camushellraiser/moviehub/main/agent'
$files = @('subtitle_translate.py','subtitle_job.py','bitcomet_details.py','subtitle_worker.py')
foreach ($file in $files) {
    Invoke-WebRequest "$base/$file" -OutFile (Join-Path $PWD $file)
}
python -m pip install langdetect
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
python -m py_compile @files
if ($LASTEXITCODE -ne 0) { throw 'Module syntax validation failed' }
Write-Host 'Subtitle modules installed. Existing agent unchanged.'
