param([string]$LegacySource, [string]$UpscaleResources)

# Run with Windows PowerShell on an interactive desktop. An optional pre-1.11
# project directory exercises its actual server with empty, isolated archives.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class DesktopTestWindow {
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hwnd, uint msg, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr hwnd);
}
'@
$source = Split-Path $PSScriptRoot
$temp = Join-Path ([IO.Path]::GetTempPath()) ('pea-desktop-' + [Guid]::NewGuid().ToString('N'))
$project = Join-Path $temp '测试 档案'
$other = Join-Path $temp '另一份档案'
$owned = [Collections.Generic.List[Diagnostics.Process]]::new()

function Wait-For($name, [scriptblock]$check) {
    $until = [DateTime]::UtcNow.AddSeconds(25)
    do {
        $result = & $check
        if ($result) { return $result }
        Start-Sleep -Milliseconds 120
    } while ([DateTime]::UtcNow -lt $until)
    if ($app -and !$app.Process.HasExited) {
        $labels = $app.Window.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition)
        Write-Host (($labels | ForEach-Object { $_.Current.Name } | Where-Object { $_ }) -join ' / ')
    }
    throw "Timed out: $name"
}

function Find-Control($element, $name) {
    $condition = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $name)
    $element.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
}

function Open-Console {
    $entry = Join-Path $project '娱乐档案.exe'
    $stub = Start-Process -FilePath $entry -WorkingDirectory $temp -WindowStyle Hidden -PassThru
    $row = Wait-For 'desktop process' {
        Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe' AND ParentProcessId = $($stub.Id)"
    }
    $gui = Get-Process -Id $row.ProcessId
    $null = $gui.Handle
    $owned.Add($gui)
    $handle = Wait-For 'desktop window' {
        $gui.Refresh()
        if ($gui.HasExited) { throw 'Desktop exited before showing its window' }
        if ($gui.MainWindowHandle -ne [IntPtr]::Zero) { $gui.MainWindowHandle }
    }
    @{ Process = $gui; Window = [Windows.Automation.AutomationElement]::FromHandle($handle); Handle = $handle }
}

function Click-Button($app, $name) {
    $button = Wait-For $name { Find-Control $app.Window $name }
    if (!$button.Current.IsEnabled) { throw "Disabled: $name" }
    $hwnd = [IntPtr]$button.Current.NativeWindowHandle
    $id = [DesktopTestWindow]::GetDlgCtrlID($hwnd) -band 65535
    $null = [DesktopTestWindow]::PostMessage($app.Handle, 0x111, [IntPtr]$id, $hwnd)
}

function Answer-Dialog($app, [int]$answer) {
    $condition = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ProcessIdProperty, $app.Process.Id)
    $dialog = Wait-For 'confirmation' {
        $child = $app.Window.FindFirst([Windows.Automation.TreeScope]::Descendants,
            [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ClassNameProperty, '#32770'))
        if ($child) { return $child }
        [Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Children, $condition) |
            Where-Object { $_.Current.ClassName -eq '#32770' }
    }
    $null = [DesktopTestWindow]::PostMessage([IntPtr]$dialog.Current.NativeWindowHandle, 0x111, [IntPtr]$answer, [IntPtr]0)
}

function Request-Close($app) {
    $null = [DesktopTestWindow]::PostMessage($app.Handle, 0x10, [IntPtr]0, [IntPtr]0)
}

function Read-Record {
    $file = Join-Path $project '.pea-control\service.json'
    if (Test-Path -LiteralPath $file) { Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json }
}

function Copy-ServerFiles($from, $to) {
    foreach ($name in @('server.py', 'update_release.py', 'VERSION', 'web')) {
        Copy-Item -LiteralPath (Join-Path $from $name) -Destination $to -Recurse -Force
    }
    $modules = Join-Path $from 'archive_core'
    if (Test-Path -LiteralPath $modules -PathType Container) {
        $target = Join-Path $to 'archive_core'
        $null = New-Item -ItemType Directory -Path $target -Force
        Get-ChildItem -LiteralPath $modules -File -Filter '*.py' | Copy-Item -Destination $target -Force
    }
}

function Start-ExternalService($folder) {
    $portFinder = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $portFinder.Start()
    $port = $portFinder.LocalEndpoint.Port
    $portFinder.Stop()
    $env:GRDAG_PORT = "$port"
    $process = Start-Process python.exe -ArgumentList '-B server.py' -WorkingDirectory $folder -WindowStyle Hidden -PassThru
    $owned.Add($process)
    $null = Wait-For 'external listener' {
        try { (Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$port/" -TimeoutSec 1).StatusCode -eq 200 } catch { }
    }
    $process
}

$saved = @{}
foreach ($name in @('GRDAG_NO_BROWSER', 'GRDAG_BASE_DIR', 'GRDAG_PORT', 'PEA_UPDATE_INSTANCE',
                    'PEA_TMDB_READ_TOKEN', 'PEA_PROVIDER_CONFIG_DIR')) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
    [Environment]::SetEnvironmentVariable($name, $null)
}
$env:GRDAG_NO_BROWSER = '1'
$env:PEA_PROVIDER_CONFIG_DIR = Join-Path $temp 'config'
try {
    $null = New-Item $project -ItemType Directory -Force
    Copy-ServerFiles $source $project
    foreach ($name in @('娱乐档案.exe', 'desktop.ps1')) {
        Copy-Item -LiteralPath (Join-Path $source $name) -Destination $project -Recurse
    }
    $app = Open-Console
    $null = Wait-For 'healthy archive' { Find-Control $app.Window '服务正在运行' }
    $first = Read-Record
    $page = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$($first.port)/" -TimeoutSec 3
    if ($page.StatusCode -ne 200) { throw 'Archive page unavailable' }
    if ($UpscaleResources) {
        $component = Join-Path $project '.pea-control\upscayl-2.15.0'
        foreach ($file in @('bin\upscayl-bin.exe','bin\vcomp140.dll','bin\vcomp140d.dll',
                            'models\upscayl-lite-4x.bin','models\upscayl-lite-4x.param')) {
            $dest = Join-Path $component $file
            $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest))
            Copy-Item -LiteralPath (Join-Path $UpscaleResources $file) -Destination $dest
        }
        Add-Type -AssemblyName System.Drawing
        $address = "http://127.0.0.1:$($first.port)"
        $urls = foreach ($size in @('375x250','239x317')) {
            $w, $h = $size.Split('x')
            $im = [Drawing.Bitmap]::new([int]$w, [int]$h)
            $g = [Drawing.Graphics]::FromImage($im)
            $g.Clear([Drawing.Color]::SteelBlue)
            $g.FillEllipse([Drawing.Brushes]::Coral,11,14,60,60)
            $buf = [IO.MemoryStream]::new()
            $im.Save($buf, [Drawing.Imaging.ImageFormat]::Png)
            $reply = Invoke-RestMethod "$address/api/backgrounds/local" -Method Post -ContentType 'application/octet-stream' -Body $buf.ToArray()
            $buf.Dispose(); $g.Dispose(); $im.Dispose()
            $reply.image.url
        }
        $body = @{title='GPU fixture'; category='game'; immersiveBackgroundUrls=$urls} | ConvertTo-Json
        $null = Invoke-RestMethod "$address/api/works" -Method Post -ContentType 'application/json' -Body $body
    }
    Click-Button $app '大图高清化'
    $tool = Wait-For 'upscale dialog' {
        $condition = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, '大图高清化')
        $app.Window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) |
            Where-Object { $_.Current.ControlType -eq [Windows.Automation.ControlType]::Window } | Select-Object -First 1
    }
    $panel = @{ Window = $tool; Handle = [IntPtr]$tool.Current.NativeWindowHandle }
    if ($UpscaleResources) {
        $null = Wait-For 'eligible selection' { Find-Control $tool '已选整组 2 张，本次处理 2 张，已达标 0 张。' }
        Click-Button $panel '整组高清化'
        $null = Wait-For 'completed batch' { Find-Control $tool '2 / 2    已高清化 2 张，更新 2 处绑定。绑定变更跳过 0 张，失败 0 张。' }
        $null = Wait-For 'refreshed inventory' { Find-Control $tool '已选整组 0 张，本次处理 0 张，已达标 0 张。' }
        $items = Get-Content -Raw -Encoding UTF8 (Join-Path $project 'data\library.json') | ConvertFrom-Json
        $expected = @('2160x1440','1086x1440')
        for ($i = 0; $i -lt 2; $i++) {
            $name = [IO.Path]::GetFileName($items.works[0].immersiveBackgroundUrls[$i])
            $output = [Drawing.Image]::FromFile((Join-Path $project "data\covers\$name"))
            try {
                if ("$($output.Width)x$($output.Height)" -ne $expected[$i]) { throw 'Incorrect aspect ratio or sequence' }
            } finally { $output.Dispose() }
        }
        'PASS  grouping, whole-group selection, GPU batch, exact landscape and portrait dimensions'
    } else {
        $null = Wait-For 'empty inventory' { Find-Control $tool '已选整组 0 张，本次处理 0 张，已达标 0 张。' }
        if ((Find-Control $tool '整组高清化').Current.IsEnabled) { throw 'Enabled empty batch' }
    }
    Click-Button $panel '关闭'
    $null = Start-Process (Join-Path $project '娱乐档案.exe') -WindowStyle Hidden -Wait
    Start-Sleep -Milliseconds 700
    $consoles = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains((Join-Path $project 'desktop.ps1')) })
    if ($consoles.Count -ne 1 -or $consoles[0].ProcessId -ne $app.Process.Id -or (Read-Record).pid -ne $first.pid) { throw 'Duplicate instance' }
    Click-Button $app '重启'
    Answer-Dialog $app 1
    $null = Wait-For 'new service' { $rec = Read-Record; $rec -and $rec.instance -ne $first.instance }
    $null = Wait-For 'restarted archive' { Find-Control $app.Window '服务正在运行' }
    Request-Close $app
    Answer-Dialog $app 2
    $null = Wait-For 'cancel keeps archive running' { Find-Control $app.Window '服务正在运行' }
    Request-Close $app
    Answer-Dialog $app 1
    $null = Wait-For 'close stops service' { $app.Process.HasExited -and !(Read-Record) }
    'PASS  EXE launch, duplicate launch, restart, cancel and close'

    # Simulate a saved PID now used by an unrelated Python process.
    $unrelated = Start-Process python.exe -ArgumentList '-c "import time; time.sleep(160)"' -WindowStyle Hidden -PassThru
    $owned.Add($unrelated)
    $first.pid = $unrelated.Id
    $first | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $project '.pea-control\service.json') -Encoding UTF8
    $app = Open-Console
    $null = Wait-For 'stale record recovery' { Find-Control $app.Window '服务正在运行' }
    if ((Read-Record).pid -eq $unrelated.Id) { throw 'Reused PID adopted' }
    Request-Close $app
    Answer-Dialog $app 1
    $null = Wait-For 'stale record exit' { $app.Process.HasExited -and !(Read-Record) }
    if ($unrelated.HasExited) { throw 'Unrelated process stopped' }
    'PASS  stale record, unrelated PID survives'

    $null = New-Item $other -ItemType Directory -Force
    Copy-ServerFiles $project $other
    $external = Start-ExternalService $other
    $otherControl = Join-Path $other '.pea-control'
    $foreignRecord = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $otherControl 'service.json') | ConvertFrom-Json
    foreach ($hasProjectPath in @($true, $false)) {
        if (!$hasProjectPath) { $foreignRecord.PSObject.Properties.Remove('project') }
        $foreignRecord | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $project '.pea-control\service.json') -Encoding UTF8
        $app = Open-Console
        $null = Wait-For 'independent copy' { Find-Control $app.Window '服务正在运行' }
        if ((Read-Record).instance -eq $foreignRecord.instance) { throw 'Copied service record adopted' }
        Request-Close $app
        Answer-Dialog $app 1
        $null = Wait-For 'copy closes' { $app.Process.HasExited -and !(Read-Record) }
        if ($external.HasExited) { throw 'Original archive stopped' }
    }
    [IO.File]::WriteAllBytes((Join-Path $otherControl ('stop-' + $foreignRecord.stop)), [byte[]]@())
    $null = Wait-For 'fixture stops' { $external.HasExited }
    'PASS  copied live state, with and without a recorded project directory'

    # Delay the copied backend before it can publish any service state.
    $serverPath = Join-Path $project 'server.py'
    $currentCode = [IO.File]::ReadAllText($serverPath)
    $slowStart = "import time; time.sleep(80)`n"
    [IO.File]::WriteAllText($serverPath, $slowStart)
    $app = Open-Console
    if (Read-Record) { throw 'Service ready before the launcher appeared' }
    $null = Wait-For 'starting service' { Find-Control $app.Window '正在启动服务' }
    $waiting = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($serverPath) }
    $child = Get-Process -Id $waiting.ProcessId
    $null = $child.Handle
    $owned.Add($child)
    Request-Close $app
    Answer-Dialog $app 1
    $null = Wait-For 'close during stalled startup' { $app.Process.HasExited -and $child.HasExited }
    [IO.File]::WriteAllText($serverPath, $currentCode)
    'PASS  launcher visible before service, one close request during stalled startup'

    if ($LegacySource) {
        foreach ($folder in @($project, $other)) {
            $null = New-Item $folder -ItemType Directory -Force
            Copy-ServerFiles $LegacySource $folder
        }
        $foreign = Start-ExternalService $other
        $legacy = Start-ExternalService $project
        $app = Open-Console
        $null = Wait-For 'legacy identified' { Find-Control $app.Window '旧版后台正在运行' }
        Click-Button $app '停止'
        Answer-Dialog $app 1
        $null = Wait-For 'legacy stopped' { $legacy.HasExited -and (Find-Control $app.Window '服务已停止') }
        if ($foreign.HasExited) { throw 'Wrong archive stopped' }
        if (Get-ChildItem -LiteralPath (Join-Path $project 'web') -Filter '.pea-check-*.tmp' -Force) { throw 'Leaked probe' }
        Request-Close $app
        $null = Wait-For 'legacy console closes' { $app.Process.HasExited }
        'PASS  two relative-path legacy servers, only this archive stops'
    }
} finally {
    foreach ($process in $owned) {
        if (!$process.HasExited) { $process.Kill(); $null = $process.WaitForExit(5000) }
        $process.Dispose()
    }
    foreach ($row in (Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe' OR Name = 'powershell.exe'")) {
        if ($row.CommandLine -and $row.CommandLine.Contains((Join-Path $project 'server.py'))) {
            Stop-Process -Id $row.ProcessId -ErrorAction SilentlyContinue
        }
    }
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    $parent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($temp)) -eq $parent -and (Split-Path $temp -Leaf) -match '^pea-desktop-[a-f0-9]{32}$') {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
