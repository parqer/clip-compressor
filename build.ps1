# Builds dist\ClipCompressor.exe: one file with Python, tkinterdnd2, ffmpeg and ffprobe inside.
# Needs: Python with pyinstaller + tkinterdnd2, and ffmpeg/ffprobe on PATH (those get bundled).
# Run from the repo folder:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$ffmpeg  = (Get-Command ffmpeg  -ErrorAction Stop).Source
$ffprobe = (Get-Command ffprobe -ErrorAction Stop).Source
Write-Host "Bundling $ffmpeg"
Write-Host "Bundling $ffprobe"

py -3 -m PyInstaller ClipCompressor.pyw `
    --name ClipCompressor `
    --onefile --windowed --noconfirm --clean `
    --icon icon.ico `
    --add-data "icon.ico;." `
    --add-binary "$ffmpeg;ffmpeg" `
    --add-binary "$ffprobe;ffmpeg" `
    --collect-all tkinterdnd2
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# GPL: ship the license text alongside the exe.
Copy-Item LICENSE dist\LICENSE.txt -Force
$exe = Get-Item dist\ClipCompressor.exe
Write-Host ("Built {0} ({1:N0} MB)" -f $exe.FullName, ($exe.Length / 1MB))
