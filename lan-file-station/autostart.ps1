param([switch]$Disable)
$ErrorActionPreference = 'Stop'
$startup = [Environment]::GetFolderPath('Startup')
$link = Join-Path $startup 'LAN File Station.lnk'
if ($Disable) {
    if (Test-Path $link) { Remove-Item -LiteralPath $link }
    Write-Output 'Autostart disabled.'
    exit
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $python)) { throw 'Run setup.bat first.' }
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($link)
$s.TargetPath = $python
$s.Arguments = '"' + (Join-Path $PSScriptRoot 'lan_transfer.pyw') + '" --tray'
$s.WorkingDirectory = $PSScriptRoot
$s.Save()
Write-Output 'Autostart enabled.'
