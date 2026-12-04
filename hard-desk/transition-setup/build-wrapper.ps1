param([switch] $Qa)

$ErrorActionPreference = 'Stop'
$work = (Resolve-Path -LiteralPath 'C:/htarget/crm-field-kept-queues-20261204').Path
$sourceRoot = if ($Qa) { "$work/qa-source" } else { "$work/source" }
$desktop = (Resolve-Path -LiteralPath "$sourceRoot/hard-desk").Path
New-Item -ItemType Directory -Force -Path "$work/package" | Out-Null
$version = (Get-Content -Raw -LiteralPath "$desktop/package.json" | ConvertFrom-Json).version
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid release version' }
$payloads = if ($Qa) { 'transition-qa' } else { 'transition-payloads' }
$suffix = if ($Qa) { '-qa' } else { '' }
$hard = (Resolve-Path -LiteralPath "$desktop/$payloads/hard/hard-$version-setup.exe").Path
$soft = (Resolve-Path -LiteralPath "$desktop/$payloads/soft/soft-$version-setup.exe").Path
$hardHash = (Get-FileHash -LiteralPath $hard -Algorithm SHA256).Hash.ToLowerInvariant()
$softHash = (Get-FileHash -LiteralPath $soft -Algorithm SHA256).Hash.ToLowerInvariant()
$command = "import pathlib,subprocess,sys; pathlib.Path(sys.argv[1]).write_bytes(subprocess.check_output(['git','diff','--binary','--','hard-desk',':(exclude)hard-desk/installer/bin/process-check.exe'],cwd=sys.argv[2]))"
$patchPath = Join-Path $PSScriptRoot 'windows-source.patch'
python -c $command $patchPath "$work/source"
if ($LASTEXITCODE -ne 0) { throw 'Could not verify application sources' }
$patchHash = (Get-FileHash -LiteralPath $patchPath -Algorithm SHA256).Hash.ToLowerInvariant()
foreach ($inner in @(@{ Product = 'hard'; Path = $hard; Hash = $hardHash }, @{ Product = 'soft'; Path = $soft; Hash = $softHash })) {
    $receipt = Get-Content -Raw -LiteralPath ($inner.Path + '.build.json') | ConvertFrom-Json
    if ($receipt.product -ne $inner.Product -or $receipt.version -ne $version -or $receipt.qa -ne $Qa.IsPresent -or
        $receipt.source -ne $patchHash -or $receipt.sha256 -ne $inner.Hash) { throw 'Inner installer differs from the checked source or build' }
}
$csc = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
$gate = Join-Path $work "package\gate$suffix.exe"
$compilerArguments = @('/nologo', '/target:winexe', '/platform:x64', '/codepage:65001', '/reference:System.Web.Extensions.dll', '/reference:System.Security.dll', '/reference:Microsoft.CSharp.dll', '/reference:System.Windows.Forms.dll', '/reference:System.Drawing.dll', "/out:$gate")
if ($Qa) { $compilerArguments += '/define:TRANSITION_QA' }
$compilerArguments += @((Join-Path $PSScriptRoot 'TransitionGate.cs'), (Join-Path $PSScriptRoot 'WindowsRecords.cs'), (Join-Path $PSScriptRoot 'WindowsShortcuts.cs'))
& $csc @compilerArguments
if ($LASTEXITCODE -ne 0) { throw 'Windows profile gate did not build' }
$makensis = Get-ChildItem -LiteralPath "$env:LOCALAPPDATA/electron-builder/Cache/nsis-3.0.4.1" -Filter makensis.exe -Recurse |
  Where-Object { $_.Directory.Name -like 'nsis-3.0.4.1-*' } | Select-Object -First 1 -ExpandProperty FullName
if (!$makensis) { throw 'Pinned NSIS compiler is missing' }
$output = Join-Path $work "package\field-transition-install-v4$suffix.exe"
$temporary = Join-Path $work ('package\build-' + [guid]::NewGuid().ToString('N') + '.exe')
& $makensis /V2 /INPUTCHARSET UTF8 "/DOUTPUT=$temporary" "/DGATE=$gate" "/DHARD=$hard" "/DSOFT=$soft" "/DHARD_HASH=$hardHash" "/DSOFT_HASH=$softHash" "/DVERSION=$version" (Join-Path $PSScriptRoot 'transition-install.nsi')
if ($LASTEXITCODE -ne 0) { throw 'Transition wrapper did not build' }
if (Test-Path -LiteralPath $output) { [IO.File]::Replace($temporary, $output, [NullString]::Value) }
else { [IO.File]::Move($temporary, $output) }
$digest = Get-FileHash -LiteralPath $output -Algorithm SHA256
$sourceHashes = [ordered]@{}
foreach ($name in @('TransitionGate.cs', 'WindowsRecords.cs', 'WindowsShortcuts.cs', 'transition-install.nsi', 'windows-source.patch', 'build-wrapper.ps1')) {
    $sourceHashes[$name] = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant()
}
$receipt = [ordered]@{ qa = $Qa.IsPresent; version = $version; bundle = $digest.Hash.ToLowerInvariant(); sources = $sourceHashes; payloads = @{ hard = $hardHash; soft = $softHash } }
Set-Content -LiteralPath ($output + '.build.json') -Encoding UTF8 -Value ($receipt | ConvertTo-Json -Depth 4)
$digest
