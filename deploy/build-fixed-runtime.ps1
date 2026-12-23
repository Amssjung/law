param(
    [Parameter(Mandatory)][string]$Cab,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$Sha256
)

$ErrorActionPreference = 'Stop'
$desktop = (Resolve-Path (Join-Path $PSScriptRoot '../desktop')).Path
$source = (Resolve-Path -LiteralPath $Cab).Path
if ([IO.Path]::GetExtension($source) -ne '.cab' -or (Get-FileHash -LiteralPath $source).Hash -ne $Sha256) {
    throw 'WebView2 CAB SHA-256 mismatch'
}
function Assert-MicrosoftSignature([string]$File) {
    $signature = Get-AuthenticodeSignature -LiteralPath $File
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '^CN=Microsoft Corporation,') {
        throw 'A valid Microsoft Corporation signature is required'
    }
}
Assert-MicrosoftSignature $source
$relative = 'target/webview2-' + [guid]::NewGuid().ToString('N')
$stage = Join-Path "$desktop/src-tauri" $relative
New-Item -ItemType Directory -Path $stage | Out-Null
& expand.exe $source '-F:*' $stage | Out-Null
if ($LASTEXITCODE) { throw 'WebView2 CAB extraction failed' }
$runtime = @(Get-ChildItem -LiteralPath $stage -File -Recurse -Filter msedgewebview2.exe)
if ($runtime.Count -ne 1) { throw 'Expected one WebView2 runtime' }
Assert-MicrosoftSignature $runtime[0].FullName
$stream = [IO.File]::OpenRead($runtime[0].FullName)
try {
    $reader = [IO.BinaryReader]::new($stream)
    $stream.Position = 0x3c
    $stream.Position = $reader.ReadInt32() + 4
    if ($reader.ReadUInt16() -ne 0x8664) { throw 'Expected x64 WebView2 runtime' }
} finally {
    $stream.Dispose()
}
$folder = $runtime[0].Directory.FullName.Substring("$desktop\src-tauri\".Length).Replace('\', '/')
$config = Join-Path "$desktop/src-tauri" "$relative.json"
$override = @{bundle=@{windows=@{webviewInstallMode=@{type='fixedRuntime';path=$folder};nsis=@{compression='zlib'}}}}
[IO.File]::WriteAllText($config, ($override | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
$version = (Get-Content "$desktop/src-tauri/tauri.conf.json" -Raw | ConvertFrom-Json).version
$output = Join-Path "$desktop/src-tauri/target/release/bundle/nsis" "LawFirmAgent_$($version)_x64-setup.exe"
$offline = Join-Path (Split-Path $output) "LawFirmAgent_$($version)_x64-fixed-setup.exe"
Write-Output "Verified Microsoft x64 runtime $($runtime[0].VersionInfo.ProductVersion) SHA256 $Sha256"
Push-Location $desktop
try {
    if (Test-Path $output) { Copy-Item -LiteralPath $output -Destination "$stage.standard" }
    & npm.cmd run tauri:release -- --config $config --bundles nsis
    if ($LASTEXITCODE) { throw 'Tauri fixed runtime build failed' }
    if ((Get-Item -LiteralPath $output).Length -lt 100MB) { throw 'Unexpected installer size' }
    Move-Item -LiteralPath $output -Destination $offline -Force
    Write-Output "Offline installer $offline SHA256 $((Get-FileHash -LiteralPath $offline).Hash)"
} finally {
    if (Test-Path "$stage.standard") { Copy-Item -LiteralPath "$stage.standard" -Destination $output -Force }
    Pop-Location
}
