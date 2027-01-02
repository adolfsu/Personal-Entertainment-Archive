param()
$ErrorActionPreference = 'Stop'
$source = Split-Path $PSScriptRoot
$temp = Join-Path ([IO.Path]::GetTempPath()) ('pea-desktop-smoke-' + [Guid]::NewGuid().ToString('N'))
$project = Join-Path $temp 'project'
$app = $null
$serverPid = $null
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class PeaDesktopSmoke { [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l); }
'@
function Wait-Until([scriptblock]$Check, [string]$Name, [int]$Seconds = 25) {
  $until = [DateTime]::UtcNow.AddSeconds($Seconds)
  do { $value = & $Check; if ($value) { return $value }; Start-Sleep -Milliseconds 200 } while ([DateTime]::UtcNow -lt $until)
  throw "Timed out waiting for $Name"
}
function Read-Record {
  $path = Join-Path $project '.pea-control/service.json'
  if (Test-Path -LiteralPath $path) { Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json }
}
try {
  $null = New-Item -ItemType Directory -Path $project -Force
  foreach ($name in @('server.py','update_release.py','VERSION','web','archive_core')) { Copy-Item -LiteralPath (Join-Path $source $name) -Destination $project -Recurse -Force }
  Copy-Item -LiteralPath (Join-Path $source 'desktop/target/release/pea-desktop.exe') -Destination (Join-Path $project '娱乐档案.exe')
  # 桌面启动会自动检查更新，测试副本只读取离线结果。
  Add-Content -LiteralPath (Join-Path $project 'update_release.py') -Encoding utf8 -Value "`nfetch_release = lambda: None"
  $env:PEA_TMDB_READ_TOKEN = ''
  $env:GRDAG_SKIP_PROXY_DETECT = '1'
  $env:GRDAG_NO_BROWSER = '1'
  $env:PEA_PROVIDER_CONFIG_DIR = Join-Path $temp 'provider-config'
  $app = Start-Process -FilePath (Join-Path $project '娱乐档案.exe') -WorkingDirectory $project -PassThru
  $record = Wait-Until { $r = Read-Record; if ($r -and $r.desktop -match '^[a-f0-9]{32}$') { $r } } 'desktop-owned service record'
  $serverPid = [int]$record.pid
  if ($record.port -ne 8777) { throw 'Unexpected service port' }
  $health = Wait-Until { try { Invoke-RestMethod -Uri 'http://127.0.0.1:8777/api/update/health' -TimeoutSec 1 } catch { $null } } 'local health endpoint'
  if ($health.instance -ne $record.instance -or $health.version -ne (Get-Content (Join-Path $project 'VERSION' ) -Raw).Trim()) { throw 'Health response does not match the desktop-owned service' }
  $page = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8777/' -TimeoutSec 3
  if ($page.StatusCode -ne 200) { throw 'Archive page did not return HTTP 200' }
  $same = Start-Process -FilePath (Join-Path $project '娱乐档案.exe') -WorkingDirectory $project -PassThru -Wait
  Start-Sleep -Milliseconds 500
  if ($app.HasExited -or (Read-Record).pid -ne $serverPid) { throw 'Second launch replaced or stopped the running instance' }
  if ($app.MainWindowHandle -ne [IntPtr]::Zero) { $null = [PeaDesktopSmoke]::PostMessage($app.MainWindowHandle, 0x10, [IntPtr]::Zero, [IntPtr]::Zero) } else { throw 'Desktop window was not created' }
  $null = Wait-Until { $app.Refresh(); if ($app.HasExited) { $true } } 'desktop exit' 12
  $null = Wait-Until { try { $client = [Net.Sockets.TcpClient]::new(); $client.Connect('127.0.0.1',8777); $client.Close(); $false } catch { $true } } 'service shutdown' 12
  if (!$app.HasExited) { throw 'Desktop process survived close request' }
  if (Get-Process -Id $serverPid -ErrorAction SilentlyContinue) { throw 'Backend survived normal close' }
  if (Read-Record) { throw 'Service record survived normal close' }
  $serverPid = $null
  'PASS desktop window launch, owned backend health, page response, single-instance launch, and close cleanup'
} finally {
  if ($app) { $app.Refresh(); if (!$app.HasExited) { $app.Kill(); $null = $app.WaitForExit(5000) } }
  if ($serverPid) { try { $child = Get-Process -Id $serverPid -ErrorAction Stop; $child.Kill(); $null = $child.WaitForExit(3000) } catch {} }
  $parent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
  if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($temp)) -eq $parent -and (Split-Path $temp -Leaf) -match '^pea-desktop-smoke-[a-f0-9]{32}$') { Remove-Item -LiteralPath $temp -Recurse -Force }
}
