Write-Host "1. Building Uninstaller (Uninstall.exe)..." -ForegroundColor Cyan
.\.venv\Scripts\pyinstaller.exe installer\Uninstall.spec --noconfirm

if ($LASTEXITCODE -ne 0) {
    Write-Host "Failed to build uninstaller!" -ForegroundColor Red
    exit 1
}

Write-Host "2. Building Carbon Atom Main Application..." -ForegroundColor Cyan
.\.venv\Scripts\pyinstaller.exe installer\CarbonAtom.spec --noconfirm

if ($LASTEXITCODE -ne 0) {
    Write-Host "Failed to build main application!" -ForegroundColor Red
    exit 1
}

Write-Host "Bundling uninstaller into application bundle..." -ForegroundColor Cyan
if (Test-Path "dist\Uninstall.exe") {
    Copy-Item "dist\Uninstall.exe" -Destination "dist\CarbonAtom\Uninstall.exe" -Force
}
if (Test-Path "installer\uninstall.cmd") {
    Copy-Item "installer\uninstall.cmd" -Destination "dist\CarbonAtom\uninstall.cmd" -Force
}

Write-Host "3. Building Setup Wizard (CarbonAtom_Setup.exe)..." -ForegroundColor Cyan
.\.venv\Scripts\pyinstaller.exe installer\CarbonAtom_Setup.spec --noconfirm

if ($LASTEXITCODE -ne 0) {
    Write-Host "Failed to build setup wizard!" -ForegroundColor Red
    exit 1
}

Write-Host "============================================================" -ForegroundColor Green
Write-Host " Build complete! Setup is located at: dist\CarbonAtom_Setup.exe" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
