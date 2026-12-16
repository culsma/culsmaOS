param(
    [Parameter(Mandatory=$true)][string]$SourceManifest,
    [Parameter(Mandatory=$true)][string]$Output,
    [string]$Root = 'C:\CulsmaBuild'
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$Command exited with code $LASTEXITCODE." }
}
$source = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$python = Join-Path $Root 'python\python.exe'
$product = Join-Path $Output 'CulsmaOS'
$packaged = Join-Path $product 'runtime\python.exe'
Invoke-Checked $packaged @('-I',(Join-Path $PSScriptRoot 'smoke_product.py'),$product)
# Install pytest into the build host environment. Run against installed product
# dependencies by adding pytest via a separate target outside the archive.
$testDependencies = "$Output.tests"
Invoke-Checked $packaged @('-I','-m','pip','install','--upgrade','--target',$testDependencies,'pytest==8.4.2')
Push-Location $source
try {
    Invoke-Checked $packaged @('-I','-c',
        "import sys; sys.path.append(sys.argv.pop(1)); import pytest; raise SystemExit(pytest.main())",
        $testDependencies,'-q','tests/modules/remote_access','tests/modules/lifecycle_manager/test_station_service.py',
        'tests/modules/lifecycle_manager/run/test_run_cancellation.py',
        'tests/modules/file_system/test_windows_host.py','tests/architecture/test_test_layers.py',
        'tests/modules/software_updates')
} finally { Pop-Location }
# The matching release source archive supplies only the tests and their fixtures.
$qa = "$Output.driver-qa-" + [guid]::NewGuid().ToString('N').Substring(0,8)
New-Item -ItemType Directory -Path $qa | Out-Null
$qaArchive = Join-Path $qa 'tests.tar.gz'
$manifest = Get-Content -LiteralPath $SourceManifest -Raw | ConvertFrom-Json
$qaRelease = $manifest.hamilton_qa
if (!$qaRelease.url -or !$qaRelease.sha256 -or !$manifest.hamilton_version) {
    throw 'Hamilton matching test release is missing from source manifest.'
}
Invoke-WebRequest -UseBasicParsing -Uri $qaRelease.url -OutFile $qaArchive
if ((Get-FileHash $qaArchive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $qaRelease.sha256) {
    throw 'Hamilton test source archive checksum mismatch.'
}
Invoke-Checked $python @('-I','-c',
    "import sys, tarfile; tarfile.open(sys.argv[1]).extractall(sys.argv[2], filter='data')",$qaArchive,$qa)
$qaDirectory = $qaRelease.directory
if (!$qaDirectory) { $qaDirectory = 'culsma_driver_hamilton-' + $manifest.hamilton_version }
Push-Location (Join-Path $qa $qaDirectory)
try {
    Invoke-Checked $packaged @('-I','-c',
        "import os, sys; sys.path.extend([sys.argv.pop(1), os.getcwd()]); import pytest; raise SystemExit(pytest.main())",
        $testDependencies,'-q','tests/test_station_sdk_records.py','tests/test_station_labware.py','tests/test_mounted_traverse.py',
        'tests/aspiration/test_magnetic_profiles.py','tests/test_processing_load_sequence.py',
        'tests/test_hhs_parallel.py')
} finally { Pop-Location }

$installer = Join-Path $Output 'Install.ps1'
$testInstall = Join-Path $Root ('qa\' + [guid]::NewGuid().ToString('N').Substring(0,8))
$shortcutName = 'CulsmaOS Build Smoke'
& $installer -Destination $testInstall -ShortcutName $shortcutName
& $installer -Destination $testInstall -ShortcutName $shortcutName
if (!(Get-ChildItem "$testInstall.previous-*" -Directory)) {
    throw 'Full package upgrade did not retain the previous installation.'
}
