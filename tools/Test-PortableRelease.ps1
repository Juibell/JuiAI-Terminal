param([Parameter(Mandatory)][string]$Zip,[Parameter(Mandatory)][string]$Target,[Parameter(Mandatory)][string]$Report)
$ErrorActionPreference='Stop'
# Run in a fresh, offline Windows VM. Never change the port or attach to another installation.
$result=[ordered]@{success=$false; stage='extract'}
try {
    if (Test-Path -LiteralPath $Target) {throw 'Use a fresh empty destination path'}
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($Zip,$Target)
    $root=Join-Path $Target 'JuiAI-Terminal'
    $router=Join-Path $root '05_Agent-Router'
    $env:PATH="$env:SystemRoot\System32;$env:SystemRoot;$env:SystemRoot\System32\WindowsPowerShell\v1.0"
    $env:PYTHONHOME='Z:\absent-python'
    $env:PYTHONPATH='Z:\absent-modules'
    $port=(Get-Content -Raw (Join-Path $router 'settings.json') | ConvertFrom-Json).port
    if(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue){throw 'Port already in use; not testing against an existing installation'}
    $result.stage='launch'
    Start-Process -FilePath (Join-Path $root 'JuiAI-Terminal.exe') -WorkingDirectory $root
    $deadline=(Get-Date).AddSeconds(145)
    do {
        Start-Sleep -Seconds 1
        try {$health=Invoke-RestMethod "http://127.0.0.1:$port/api/health" -TimeoutSec 2} catch {$health=$null}
        $ui=Get-Process JuiAI.ControlCenter -ErrorAction SilentlyContinue | Where-Object {$_.Path -eq (Join-Path $root '15_Control-Center\App\JuiAI.ControlCenter.exe') -and $_.MainWindowHandle -ne 0}
    } until (($health.native -and $ui) -or (Get-Date) -gt $deadline)
    if (!$ui -or !$health.native -or $health.control_api -ne 1) {throw 'Native window or healthy control API not found'}
    $result.stage='verify'
    $listener=Get-NetTCPConnection -State Listen -LocalPort $port
    $bin=(Get-Process -Id $listener.OwningProcess).Path
    if($bin -ne (Join-Path $router 'python\python.exe') -or $listener.LocalAddress -ne '127.0.0.1'){throw 'Unexpected backend process or address'}
    if(Test-Path (Join-Path $router '.venv')){throw 'A development environment was created'}
    $result.nativeWindow=$ui.MainWindowTitle
    $result.python=& $bin --version
    $result.controlApi=$health.control_api
    $result.stage='close'
    if(!$ui.CloseMainWindow() -or !$ui.WaitForExit(20000)){throw 'Idle desktop app did not close normally'}
    $result.success=$true
    $result.stage='complete'
} catch {
    $result.error=$_.Exception.Message
    if ($root) {
        foreach ($name in 'launcher.log','workbench.stderr.log','native-client.stderr.log') {
            $log=Join-Path $root "12_Logs\Workbench\$name"
            if (Test-Path $log) { $result[$name]=((Get-Content $log -Tail 14) -join [Environment]::NewLine) }
        }
    }
} finally {
    $result | ConvertTo-Json | Set-Content -LiteralPath $Report -Encoding UTF8
}
if(!$result.success){exit 1}
