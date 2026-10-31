param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $InstallerArguments
)
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'USE_NATIVE_UNIX_BOOTSTRAP'
}
$python = $null
if (Get-Command py.exe -ErrorAction SilentlyContinue) {
    try {
        $python = & py.exe -3.13 -c 'import sys; print(sys.executable)' 2>$null
        if ($LASTEXITCODE -ne 0) { $python = $null }
    } catch {
        $python = $null
    }
}
if (-not $python) {
    if ($InstallerArguments.Count -and $InstallerArguments[0] -eq 'doctor') {
        throw 'APPROVED_PYTHON_313_REQUIRED'
    }
    if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
        throw 'APPROVED_PYTHON_313_OR_WINGET_REQUIRED'
    }
    & winget.exe install --id Python.Python.3.13 --exact --scope user --silent --disable-interactivity
    if ($LASTEXITCODE -ne 0) { throw 'USER_PYTHON_INSTALL_BLOCKED' }
    $python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
    if (-not (Test-Path $python)) { throw 'APPROVED_PYTHON_313_REQUIRED' }
}
if (-not $InstallerArguments.Count) { $InstallerArguments = @('install') }
if ($InstallerArguments[0] -eq 'compute') {
    $computeArguments = @($InstallerArguments | Select-Object -Skip 1)
    & $python (Join-Path $PSScriptRoot 'asc_host_container_compute.py') @computeArguments
    exit $LASTEXITCODE
}
if ($InstallerArguments[0] -eq 'control-egress') {
    $egressArguments = @($InstallerArguments | Select-Object -Skip 1)
    & $python (Join-Path $PSScriptRoot 'asc_host_egress_binding.py') @egressArguments
    exit $LASTEXITCODE
}
if ($InstallerArguments[0] -eq 'control-deploy') {
    $controlArguments = @($InstallerArguments | Select-Object -Skip 1)
    & $python (Join-Path $PSScriptRoot 'asc_host_control.py') --deploy @controlArguments
    exit $LASTEXITCODE
}
if ($InstallerArguments[0] -eq 'control-connect') {
    $controlArguments = @($InstallerArguments | Select-Object -Skip 1)
    & $python (Join-Path $PSScriptRoot 'asc_host_control.py') --connect @controlArguments
    exit $LASTEXITCODE
}
if ($InstallerArguments[0] -eq 'control-recovery') {
    $controlArguments = @($InstallerArguments | Select-Object -Skip 1)
    & $python (Join-Path $PSScriptRoot 'asc_host_control.py') @controlArguments
    exit $LASTEXITCODE
}
if ($InstallerArguments[0] -eq 'recovery') {
    $recoveryArguments = @($InstallerArguments | Select-Object -Skip 1)
    & $python (Join-Path $PSScriptRoot 'asc_host_recovery.py') @recoveryArguments
    exit $LASTEXITCODE
}
& $python (Join-Path $PSScriptRoot 'asc_host_install.py') @InstallerArguments
exit $LASTEXITCODE
