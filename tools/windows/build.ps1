param(
    [Parameter(Mandatory=$true)][string]$LanguageSource,
    [Parameter(Mandatory=$true)][string]$SourceManifest,
    [Parameter(Mandatory=$true)][string]$Output,
    [string]$Root = 'C:\CulsmaBuild',
    [string]$HamiltonWheel
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$Command exited with code $LASTEXITCODE." }
}
$source = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$python = Join-Path $Root 'python\python.exe'
$flutter = Join-Path $Root 'flutter\bin\flutter.bat'
$env:PATH = "$Root\git\cmd;$Root\flutter\bin;$Root\python;$env:PATH"
$frontend = Join-Path $source 'frontend\console'
$version = (& $flutter --version --machine | ConvertFrom-Json).frameworkVersion
$expected = (Get-Content (Join-Path $frontend '.fvmrc') -Raw | ConvertFrom-Json).flutter
if ($version -ne $expected) { throw "Flutter $expected required; found $version." }
Push-Location $frontend
try {
    Invoke-Checked $flutter @('pub','get','--enforce-lockfile')
    Invoke-Checked $flutter @('test','--no-pub','test/console/remote_access_settings_test.dart')
    Invoke-Checked $flutter @('build','windows','--release','--no-pub')
} finally { Pop-Location }
$wheels = "$Output.wheels"
New-Item -ItemType Directory -Path $wheels | Out-Null
Invoke-Checked $python @('-m','pip','wheel','--no-deps','--wheel-dir',$wheels,$LanguageSource,$source)
Push-Location (Join-Path $source 'tools')
try {
    $driverUrl = & $python -c "from build_windows_product import WindowsProductBuilder; print(WindowsProductBuilder().hamilton_release()['url'] or '')"
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the pinned Hamilton wheel.' }
    if ($HamiltonWheel) {
        Copy-Item -LiteralPath $HamiltonWheel -Destination $wheels
    } elseif ($driverUrl) {
        Invoke-Checked $python @('-m','pip','download','--no-deps','--require-hashes','--dest',$wheels,$driverUrl)
    } else {
        throw 'Pass -HamiltonWheel for an unpublished driver build.'
    }
} finally { Pop-Location }
$redist = Get-ChildItem 'C:\BuildTools\VC\Redist\MSVC\*\x64\Microsoft.VC*.CRT' -Directory | Sort-Object FullName | Select-Object -Last 1
if (!$redist) { throw 'MSVC x64 runtime is missing.' }
Invoke-Checked $python @(
    (Join-Path $source 'tools\build_windows_product.py'),
    '--runtime',(Join-Path $Root 'python.tar.gz'),
    '--native',(Join-Path $frontend 'build\windows\x64\runner\Release'),
    '--wheels',$wheels,
    '--defaults',(Join-Path $Root 'defaults'),
    '--output',$Output,
    '--vc-runtime',$redist.FullName,
    '--source-manifest',$SourceManifest
)
& (Join-Path $PSScriptRoot 'validate_product.ps1') -SourceManifest $SourceManifest -Output $Output -Root $Root
