param(
    [string]$W64DevkitBin = "C:\Users\L\.gemini\antigravity\brain\6691d522-d746-4b91-ac92-385c559bc371\scratch\w64devkit\bin"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$rustDir = Join-Path $root "rust_app"
$hostManifest = Join-Path $rustDir "webview_host\Cargo.toml"
$mainManifest = Join-Path $rustDir "Cargo.toml"
$embeddedDir = Join-Path $rustDir "embedded_ui"
New-Item -ItemType Directory -Force -Path $embeddedDir | Out-Null

$cargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
if (Test-Path $W64DevkitBin) {
    $env:PATH = "$cargoBin;$W64DevkitBin;$env:PATH"
} else {
    $env:PATH = "$cargoBin;$env:PATH"
}
# w64devkit uses static GCC without a separate libgcc_eh.a; use rustc's self-contained GNU runtime libs.
$env:RUSTFLAGS = "-C link-self-contained=yes"

Write-Host "[1/4] Building native WebView2 UI host (radar_webview_host.exe)..."
& cargo build --release --manifest-path $hostManifest
if ($LASTEXITCODE -ne 0) { throw "radar_webview_host build failed ($LASTEXITCODE)" }

$hostReleaseDir = Join-Path $rustDir "webview_host\target\release"
$hostExe = Join-Path $hostReleaseDir "radar_webview_host.exe"
if (-not (Test-Path $hostExe)) { throw "Missing $hostExe" }

$loaderDll = Get-ChildItem -Path (Join-Path $hostReleaseDir "build") -Filter "WebView2Loader.dll" -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match 'x64' } |
    Select-Object -First 1
if (-not $loaderDll) {
    $loaderDll = Get-ChildItem -Path $hostReleaseDir -Filter "WebView2Loader.dll" -Recurse -ErrorAction SilentlyContinue |
        Select-Object -First 1
}
if (-not $loaderDll) {
    $cargoRegistrySrc = Join-Path $env:USERPROFILE ".cargo\registry\src"
    if (Test-Path $cargoRegistrySrc) {
        $loaderDll = Get-ChildItem -Path $cargoRegistrySrc -Filter "WebView2Loader.dll" -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match '[\\/]x64[\\/]WebView2Loader\.dll$' } |
            Select-Object -First 1
    }
}
if (-not $loaderDll) { throw "Could not locate x64 WebView2Loader.dll in $hostReleaseDir or $env:USERPROFILE\.cargo\registry\src" }

Copy-Item -Path $hostExe -Destination (Join-Path $embeddedDir "radar_webview_host.exe") -Force
Copy-Item -Path $loaderDll.FullName -Destination (Join-Path $embeddedDir "WebView2Loader.dll") -Force
Write-Host "[2/4] Staged embedded UI host + WebView2Loader.dll ($($loaderDll.FullName))"

Write-Host "[3/4] Building single-file Rust daemon + tray (Steam倒余额助手.exe)..."
& cargo build --release --features embed_ui --manifest-path $mainManifest
if ($LASTEXITCODE -ne 0) { throw "Main Rust daemon build failed ($LASTEXITCODE)" }

$finalSrc = Join-Path $rustDir "target\release\steam_balance_radar.exe"
$finalDst = Join-Path $root "Steam倒余额助手.exe"
if (-not (Test-Path $finalSrc)) { throw "Missing $finalSrc" }
Copy-Item -Path $finalSrc -Destination $finalDst -Force
$sizeMb = [math]::Round((Get-Item $finalDst).Length / 1MB, 2)
Write-Host "[4/4] Done! Single-file native Rust EXE: $finalDst ($sizeMb MB)"
