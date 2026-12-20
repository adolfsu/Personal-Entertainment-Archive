param(
    [switch]$NoAutoStart, [switch]$FinishUpscale,
    [int]$OriginalWidth, [int]$OriginalHeight, [int]$ResultWidth, [int]$ResultHeight,
    [int]$Orientation = 1, [ValidateSet('png','jpg')][string]$ResultFormat = 'png'
)

$ErrorActionPreference = 'Stop'
if ($FinishUpscale) {
    Add-Type -AssemblyName System.Drawing
    $source = [IO.File]::OpenRead((Join-Path $PWD 'ai.png'))
    try {
        $ai = [Drawing.Image]::FromStream($source, $false, $true)
        if ([long]$ai.Width * $OriginalHeight -ne [long]$ai.Height * $OriginalWidth -or
            $ai.Height -le $OriginalHeight) { throw '引擎输出的放大比例异常' }
        $flips = @('RotateNoneFlipNone','RotateNoneFlipNone','RotateNoneFlipX','Rotate180FlipNone',
                   'RotateNoneFlipY','Rotate90FlipX','Rotate90FlipNone','Rotate270FlipX','Rotate270FlipNone')
        if ($Orientation -ne 1) { $ai.RotateFlip([Drawing.RotateFlipType]$flips[$Orientation]) }
        $result = [Drawing.Bitmap]::new($ResultWidth, $ResultHeight)
        $graphics = [Drawing.Graphics]::FromImage($result)
        $graphics.CompositingMode = 'SourceCopy'
        $graphics.InterpolationMode = 'HighQualityBicubic'
        $graphics.PixelOffsetMode = 'HighQuality'
        $attributes = [Drawing.Imaging.ImageAttributes]::new()
        $attributes.SetWrapMode([Drawing.Drawing2D.WrapMode]::TileFlipXY)
        $rect = [Drawing.Rectangle]::new(0, 0, $ResultWidth, $ResultHeight)
        $graphics.DrawImage($ai, $rect, 0, 0, $ai.Width, $ai.Height, [Drawing.GraphicsUnit]::Pixel, $attributes)
        $path = Join-Path $PWD ("result." + $ResultFormat)
        if ($ResultFormat -eq 'jpg') {
            $codec = [Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object MimeType -eq 'image/jpeg'
            $options = [Drawing.Imaging.EncoderParameters]::new(1)
            $options.Param[0] = [Drawing.Imaging.EncoderParameter]::new([Drawing.Imaging.Encoder]::Quality, [long]94)
            $result.Save($path, $codec, $options)
        } else {
            $result.Save($path, [Drawing.Imaging.ImageFormat]::Png)
        }
        $file = [IO.File]::OpenRead($path)
        $decoded = [Drawing.Image]::FromStream($file, $false, $true)
        if ($decoded.Width -ne $ResultWidth -or $decoded.Height -ne $ResultHeight) { throw '成图尺寸校验失败' }
    } finally {
        foreach ($resource in @($decoded, $file, $options, $attributes, $graphics, $result, $ai, $source)) {
            if ($null -ne $resource) { $resource.Dispose() }
        }
    }
    exit 0
}
Add-Type -AssemblyName System.Windows.Forms, System.Drawing, System.Net.Http
[Windows.Forms.Application]::EnableVisualStyles()
$project = [IO.Path]::GetFullPath($PSScriptRoot)
$control = Join-Path $project '.pea-control'
$logs = Join-Path $project 'logs'
$updateFile = Join-Path $project '.pea-updates\state.json'
$serverScript = Join-Path $project 'server.py'
$sha = [Security.Cryptography.SHA256]::Create()
$key = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($project.ToUpperInvariant()))).Replace('-', '')
$sha.Dispose()
$first = $false
$mutex = [Threading.Mutex]::new($true, "Local\PEA-Console-$key", [ref]$first)
$activate = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::AutoReset, "Local\PEA-Show-$key")
if (!$first) { $null = $activate.Set(); $activate.Dispose(); $mutex.Dispose(); exit }

$handler = [Net.Http.HttpClientHandler]::new()
$handler.UseProxy = $false
$handler.AllowAutoRedirect = $false
$http = [Net.Http.HttpClient]::new($handler)
$session = @{
    Service = $null; Launch = $null; Probe = $null; Network = $null
    Release = $null; ReleaseFor = ''; StopAt = $null; AfterStop = ''
    OpenWhenReady = !$NoAutoStart -and !$env:GRDAG_NO_BROWSER; CloseWhenReady = $false; MayClose = $false; Live = $false
    RejectedRecord = ''; DiscoverOnOpen = $true
    Issue = ''; UpdateNote = ''; LastUpdate = ''; LegacyBlocked = $false
}

function Read-LocalJson($path) {
    try {
        if ([IO.File]::Exists($path)) {
            [IO.File]::ReadAllText($path, [Text.Encoding]::UTF8) | ConvertFrom-Json
        }
    } catch { }
}

function Get-DiskVersion {
    try { [IO.File]::ReadAllText((Join-Path $project 'VERSION')).Trim().TrimStart('v', 'V') }
    catch { '暂未读取' }
}

function Get-Address($port) { "http://127.0.0.1:$port" }

function Send-Local($port, $path, $body = $null, $timeout = 45000) {
    $address = Get-Address $port
    $method = if ($null -eq $body) { [Net.Http.HttpMethod]::Get } else { [Net.Http.HttpMethod]::Post }
    $request = [Net.Http.HttpRequestMessage]::new($method, "$address$path")
    if ($null -ne $body) {
        $request.Content = [Net.Http.StringContent]::new(($body | ConvertTo-Json -Compress), [Text.Encoding]::UTF8, 'application/json')
        $null = $request.Headers.TryAddWithoutValidation('Origin', $address)
    }
    $cancel = [Threading.CancellationTokenSource]::new($timeout)
    @{ Request = $request; Cancel = $cancel; Task = $http.SendAsync($request, $cancel.Token) }
}

function Receive-Local($pending, [switch]$ProjectProbe) {
    try {
        $response = $pending.Task.GetAwaiter().GetResult()
        try {
            if ($ProjectProbe) {
                if ($response.StatusCode -eq [Net.HttpStatusCode]::NotFound -or $response.Headers.Server.ToString() -notmatch '^GRDAG/') { return }
                $null = $response.EnsureSuccessStatusCode()
            }
            $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
        }
        finally { $response.Dispose() }
    } finally {
        $pending.Request.Dispose()
        $pending.Cancel.Dispose()
    }
}

function Get-ServerProcess($processId) {
    $process = $null
    try {
        $process = [Diagnostics.Process]::GetProcessById([int]$processId)
        # Keep the original OS handle, including after PID reuse.
        $null = $process.Handle
        if (!$process.HasExited -and $process.ProcessName -match '^python(?:w|3(?:\.\d+)?)?$') { return $process }
    } catch { }
    if ($process) { $process.Dispose() }
}

function Get-LoopbackListeners {
    $listeners = @{}
    foreach ($line in (& "$env:SystemRoot\System32\netstat.exe" -ano -p tcp)) {
        if ($line -match '^\s*TCP\s+127\.0\.0\.1:(\d+)\s+0\.0\.0\.0:0\s+\S+\s+(\d+)\s*$') {
            $listeners[[int]$Matches[1]] = [int]$Matches[2]
        }
    }
    return $listeners
}

function Test-ServesProject($port) {
    # Older servers expose static files but have no project identity endpoint.
    $name = '.pea-check-' + [Guid]::NewGuid().ToString('N') + '.tmp'
    $path = Join-Path $project ('web\' + $name)
    $proof = [Guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllText($path, ('{"proof":"' + $proof + '"}'), [Text.Encoding]::ASCII)
        $reply = Receive-Local (Send-Local $port "/static/$name" $null 1000) -ProjectProbe
        return $reply.proof -ceq $proof
    } catch { return $null }
    finally { if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) } }
}

function Find-LegacyService {
    $session.LegacyBlocked = $false
    $listeners = Get-LoopbackListeners
    if (!$listeners.Count) { return }
    $bundled = Join-Path $project 'runtime\python\python.exe'
    $previousUpdate = Read-LocalJson $updateFile
    foreach ($row in (Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe'" -ErrorAction SilentlyContinue)) {
        $ports = @($listeners.Keys | Where-Object { $listeners[$_] -eq $row.ProcessId })
        if (!$ports.Count) { continue }
        if ($row.CommandLine -and $row.CommandLine -notmatch '[\\/\s"]server\.py"?\s*$') { continue }
        $process = Get-ServerProcess $row.ProcessId
        if (!$process) { continue }
        $accepted = $false
        try {
            if ($process.HasExited -or
                [Math]::Abs(($process.StartTime.ToUniversalTime() - $row.CreationDate.ToUniversalTime()).TotalSeconds) -ge 1) { continue }
            foreach ($port in $ports) {
                $sameProject = Test-ServesProject $port
                if ($sameProject -eq $false -or $process.HasExited) { continue }
                try { $answer = Receive-Local (Send-Local $port '/api/update/health' $null 700) }
                catch { $answer = $null }
                if ($null -eq $sameProject) {
                    $updatedHere = $process.Path -ieq $bundled -and $answer.instance -cmatch '^[a-f0-9]{16}$' -and
                                   $answer.instance -ceq $previousUpdate.job
                    if (!$updatedHere) {
                        if ($answer.version -or $row.CommandLine -like ('*' + [WildcardPattern]::Escape($serverScript) + '*')) {
                            $session.LegacyBlocked = $true
                        }
                        continue
                    }
                }
                if ($process.HasExited -or (Get-LoopbackListeners)[$port] -ne $process.Id) { continue }
                $stopId = ''
                $record = Read-LocalJson (Join-Path $control 'service.json')
                if ($record.stop -cmatch '^[a-f0-9]{32}$' -and $record.pid -eq $process.Id -and $record.port -eq $port -and
                    $record.instance -ceq $answer.instance -and $record.version -ceq $answer.version) {
                    $stopId = $record.stop
                }
                $accepted = $true
                return @{ Process = $process; Port = $port; Version = $answer.version; Instance = $answer.instance
                          Stop = $stopId; Verified = $true }
            }
        } finally {
            if (!$accepted) { $process.Dispose() }
        }
    }
}

function Get-UpdateStatus {
    $state = Read-LocalJson $updateFile
    $age = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [long]$state.updatedAt
    if ($state -and !$state.updatedAt) {
        try { $age = ([DateTime]::UtcNow - [IO.File]::GetLastWriteTimeUtc($updateFile)).TotalSeconds } catch { }
    }
    $active = ($state.phase -eq 'restarting' -and $age -ge 0 -and $age -lt 210) -or
              ($state.phase -eq 'downloading' -and $age -ge 0 -and $age -lt 600 -and $session.Service -and !$session.Service.Process.HasExited)
    @{ Active = $active; State = $state }
}

function Open-Archive {
    if ($session.Live) { Start-Process -FilePath (Get-Address $session.Service.Port) }
}

function Start-Archive([switch]$DiscoverOnly) {
    if ($session.Service -or $session.Launch -or (Get-UpdateStatus).Active) { return }
    $session.Issue = ''
    $session.Service = Find-LegacyService
    if ($session.Service) { $session.Live = $true; return }
    if ($session.LegacyBlocked) {
        $session.Issue = '暂时无法核对旧服务的目录。可重试，或关闭原服务后再启动。'
        return
    }
    if ($DiscoverOnly) { return }
    $exe = Join-Path $project 'runtime\python\python.exe'
    if (![IO.File]::Exists($exe)) {
        $installed = Get-Command python.exe -ErrorAction SilentlyContinue
        if (!$installed -or $installed.Source -like '*\WindowsApps\*') {
            $session.Issue = '找不到 Python。请将便携 Python 放回项目目录，或安装 Python 3。'
            return
        }
        $exe = $installed.Source
    }
    $port = 8777
    if ([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port -contains $port) { $port = 0 }
    $null = [IO.Directory]::CreateDirectory($logs)
    $saved = @{}
    $values = @{ GRDAG_BASE_DIR = $project; GRDAG_PORT = [string]$port; GRDAG_NO_BROWSER = '1'; PEA_UPDATE_INSTANCE = $null }
    foreach ($name in $values.Keys) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $values[$name], 'Process')
    }
    try {
        $options = @{
            FilePath = $exe; ArgumentList = @('-B', ('"' + $serverScript + '"'))
            WorkingDirectory = $project; WindowStyle = 'Hidden'; PassThru = $true
            RedirectStandardOutput = (Join-Path $logs 'desktop-service.log')
            RedirectStandardError = (Join-Path $logs 'desktop-service-error.log')
        }
        $session.Launch = Start-Process @options
        $null = $session.Launch.Handle
    } catch { $session.Issue = '无法启动服务。' + $_.Exception.Message }
    finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    }
}

function Ask($message) {
    [Windows.Forms.MessageBox]::Show($form, $message, $form.Text, 'OKCancel', 'Warning', 'Button2') -eq [Windows.Forms.DialogResult]::OK
}

function Stop-Archive($after = '', [switch]$Force) {
    if ((Get-UpdateStatus).Active -or $session.Network) { return }
    if (!$session.Service.Verified) {
        $launch = $session.Launch
        if ($Force -and $launch -and (Ask '启动长时间未完成。确认结束本次启动吗？')) {
            if ((Get-UpdateStatus).Active -or ![object]::ReferenceEquals($launch, $session.Launch) -or $session.Service.Verified) { return }
            if (!$launch.HasExited) { $launch.Kill() }
            $session.AfterStop = $after
            $session.StopAt = [DateTime]::UtcNow
        }
        return
    }
    $target = $session.Service
    if ($Force -or !$session.Service.Stop) {
        $warning = if ($session.Service.Stop) { '强制结束可能中断操作。确认结束后台吗？' }
                   else { '旧版后台只能通过结束进程关闭。请先保存网页内容、等当前操作完成，再确认结束。' }
        if (!(Ask $warning)) { return }
        if ((Get-UpdateStatus).Active -or ![object]::ReferenceEquals($target, $session.Service)) { return }
        if (!$target.Process.HasExited) { $target.Process.Kill() }
    } else {
        if ($session.StopAt -or !(Ask '请先保存网页中正在编辑的内容。确认继续吗？')) { return }
        if ((Get-UpdateStatus).Active -or ![object]::ReferenceEquals($target, $session.Service)) { return }
        [IO.File]::WriteAllBytes((Join-Path $control ('stop-' + $target.Stop)), [byte[]]@())
    }
    $session.AfterStop = $after
    $session.StopAt = [DateTime]::UtcNow
}

function Refresh-Service {
    if ($session.Probe -and $session.Probe.Task.IsCompleted) {
        $pending = $session.Probe
        $session.Probe = $null
        try { $reply = Receive-Local $pending } catch { $reply = $null }
        if ([object]::ReferenceEquals($session.Service, $pending.Service)) {
            $session.Live = [bool]($reply -and $reply.instance -ceq $session.Service.Instance -and
                                   $reply.version -ceq $session.Service.Version -and !$session.Service.Process.HasExited)
            if ($session.Live -and !$session.Service.Verified) {
                $session.Live = (Get-LoopbackListeners)[[int]$session.Service.Port] -eq $session.Service.Process.Id
                if ($session.Live -and !$session.Service.Project -and $session.Service.Process.Id -ne $session.Launch.Id) {
                    $session.Live = [bool](Test-ServesProject $session.Service.Port)
                }
            }
            if ($session.Live) { $session.Service.Verified = $true }
            if ($session.Live) { $session.Service.Upscale = [bool]$reply.upscale }
        }
    }
    if ($session.Service -and $session.Service.Process.HasExited) {
        $session.Service.Process.Dispose()
        $session.Service = $null
        $session.Live = $false
    }
    if ($session.Service -and !$session.Service.Verified -and [DateTime]::UtcNow -ge $session.Service.VerifyUntil) {
        $session.RejectedRecord = $session.Service.Instance
        $session.Service.Process.Dispose()
        $session.Service = $null
    }
    if (!$session.Service) {
        $record = Read-LocalJson (Join-Path $control 'service.json')
        if ($record.stop -cmatch '^[a-f0-9]{32}$' -and $record.instance -cmatch '^[a-f0-9]{16,32}$' -and
            $record.instance -cne $session.RejectedRecord -and
            (!$record.project -or $record.project -ieq $project) -and
            $record.pid -is [ValueType] -and $record.port -is [ValueType] -and $record.port -ge 1 -and $record.port -le 65535) {
            $process = Get-ServerProcess $record.pid
            if ($process) {
                $session.Service = @{ Process = $process; Port = $record.port; Version = $record.version
                                      Instance = $record.instance; Stop = $record.stop; Project = $record.project; Verified = $false
                                      VerifyUntil = [DateTime]::UtcNow.AddSeconds(5) }
            }
        }
    }
    if ($session.Service.Version -and !$session.Probe -and !$session.StopAt) {
        $session.Probe = Send-Local $session.Service.Port '/api/update/health' $null 900
        $session.Probe.Service = $session.Service
    }
}

function Receive-Update {
    if (!$session.Network -or !$session.Network.Task.IsCompleted) { return }
    $pending = $session.Network
    $session.Network = $null
    try {
        $reply = Receive-Local $pending
        if (!$reply.ok) { throw $reply.error }
        if ($pending.Action -eq 'install') {
            $session.UpdateNote = '正在下载并校验更新包…'
        } elseif ($reply.status -eq 'available') {
            $session.Release = $reply.release
            $session.ReleaseFor = $pending.Instance
            $session.UpdateNote = "可更新至 $($reply.release.version)（$($reply.release.source)）"
        } elseif ($reply.status -eq 'incompatible') {
            $session.UpdateNote = "版本 $($reply.release.version) 需要手动安装。"
        } elseif ($reply.status -eq 'unreleased') {
            $session.UpdateNote = '暂无可自动安装的正式版。'
        } else { $session.UpdateNote = '当前已是最新正式版。' }
    } catch { $session.UpdateNote = '更新操作失败。' + $_.Exception.Message }
}

function Open-Folder($path) {
    $null = [IO.Directory]::CreateDirectory($path)
    Start-Process -FilePath explorer.exe -ArgumentList ('"' + $path + '"')
}

$form = [Windows.Forms.Form]::new()
$form.Text = '娱乐档案控制台'
$launcher = Join-Path $project '娱乐档案.exe'
$appIcon = if ([IO.File]::Exists($launcher)) { [Drawing.Icon]::ExtractAssociatedIcon($launcher) }
if ($appIcon) { $form.Icon = $appIcon }
$form.ClientSize = [Drawing.Size]::new(600, 478)
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.StartPosition = 'CenterScreen'
$form.Font = [Drawing.Font]::new('Microsoft YaHei UI', 10)
$form.AutoScaleMode = 'Dpi'
$form.BackColor = [Drawing.Color]::FromArgb(249, 250, 252)
$form.ForeColor = [Drawing.Color]::FromArgb(27, 35, 46)

function Add-Label($caption, $x, $y, $width, $height, $size = 10, $bold = $false, $parent = $form) {
    $item = [Windows.Forms.Label]::new()
    $item.Text = $caption
    $style = if ($bold) { [Drawing.FontStyle]::Bold } else { [Drawing.FontStyle]::Regular }
    $item.Font = [Drawing.Font]::new($form.Font.FontFamily, [single]$size, $style)
    $item.SetBounds($x, $y, $width, $height)
    $parent.Controls.Add($item)
    $item
}

function Add-Button($caption, $x, $y, $width, $action, $parent = $form) {
    $item = [Windows.Forms.Button]::new()
    $item.Text = $caption
    $item.SetBounds($x, $y, $width, 36)
    $item.FlatStyle = 'Flat'
    $item.FlatAppearance.BorderColor = [Drawing.Color]::FromArgb(209, 217, 229)
    $item.BackColor = [Drawing.Color]::White
    $item.UseVisualStyleBackColor = $false
    $state = $session
    $item.Add_Click({
        try { & $action } catch { $state.Issue = $_.Exception.Message }
    }.GetNewClosure())
    $parent.Controls.Add($item)
    $item
}

function Add-Divider($y) {
    $line = [Windows.Forms.Panel]::new()
    $line.BackColor = [Drawing.Color]::FromArgb(220, 226, 235)
    $line.SetBounds(24, $y, 552, 1)
    $form.Controls.Add($line)
}

function Set-UpscaleSelection($ui, [switch]$Recommend) {
    $group = if ($ui.Groups.SelectedItems.Count) { $ui.Groups.SelectedItems[0].Tag }
    if ($group -and $Recommend) { $ui.Target.SelectedItem = [string]$group.recommended }
    $height = [string]$ui.Target.SelectedItem
    $eligible = if ($group -and $height) { [int]$group.eligible.PSObject.Properties[$height].Value } else { 0 }
    $ui.Summary.Text = if ($group) {
        "已选整组 $($group.count) 张，本次处理 $eligible 张，已达标 $($group.count - $eligible) 张。"
    } else { '请选择一个分组。' }
    $busy = [bool]($ui.Command -or $ui.Job.active)
    $ui.Start.Enabled = !$busy -and $ui.Job.present -and $eligible -gt 0 -and !$ui.Scan
    $ui.Groups.Enabled = !$busy
    $ui.Target.Enabled = !$busy
    $ui.Install.Enabled = !$busy
    $ui.Detect.Enabled = !$busy
    $ui.Folder.Enabled = !$busy
    $ui.Refresh.Enabled = !$busy -and !$ui.Scan
    $ui.Cancel.Enabled = !$ui.Command -and $ui.Job.active -and $ui.Job.phase -ne 'committing'
    $ui.Details.Enabled = @($ui.Job.issues | Where-Object { $_ }).Count -gt 0
}

function Set-UpscaleStatus($ui, $job) {
    $previous = $ui.Job
    $ui.Job = $job
    $ui.Engine.Text = if ($job.tested) { 'Upscayl Lite  ·  显卡检测通过' }
                      elseif ($job.present) { '已找到 Upscayl 组件  ·  待检测' }
                      else { '首次使用可安装高清化组件，约 9 MB' }
    $ui.Status.Text = if ($job.total -gt 0) { "$($job.done) / $($job.total)    $($job.message)" } else { $job.message }
    if ($job.active -and !$job.total) { $ui.Progress.Style = 'Marquee' }
    else {
        $ui.Progress.Style = 'Continuous'
        $ui.Progress.Maximum = [Math]::Max(1, [int]$job.total)
        $ui.Progress.Value = [Math]::Min($ui.Progress.Maximum, [int]$job.done)
    }
    if ($previous.active -and !$job.active -and !$ui.Scan) {
        $ui.Scan = Send-Local $ui.Port '/api/upscale/catalog'
    }
    Set-UpscaleSelection $ui
}

function Invoke-UpscaleAction($ui, $operation, $body) {
    if ($ui.Command) { return }
    $ui.Command = Send-Local $ui.Port "/api/upscale/$operation" $body
    Set-UpscaleSelection $ui
}

function Read-UpscaleDialog($ui) {
    foreach ($field in @('Scan', 'Poll', 'Command')) {
        $pending = $ui[$field]
        if (!$pending -or !$pending.Task.IsCompleted) { continue }
        $ui[$field] = $null
        $reply = Receive-Local $pending
        if (!$reply.ok) { throw $reply.error }
        if ($field -ne 'Scan') {
            Set-UpscaleStatus $ui $reply
            continue
        }
        $selected = if ($ui.Groups.SelectedItems.Count) { $ui.Groups.SelectedItems[0].Tag.id }
        $ui.Groups.BeginUpdate()
        try {
            $ui.Groups.Items.Clear()
            $first = $null
            foreach ($group in $reply.groups) {
                $row = [Windows.Forms.ListViewItem]::new([string]$group.label)
                $row.SubItems.AddRange([string[]]@($group.span, $group.count, "$($group.recommended) px"))
                $row.Tag = $group
                $null = $ui.Groups.Items.Add($row)
                if ($selected -eq $group.id -or (!$first -and $group.count)) { $first = $row }
            }
            if (!$first) { $first = $ui.Groups.Items[0] }
            $first.Selected = $true
        } finally { $ui.Groups.EndUpdate() }
        $excluded = @($reply.excluded.PSObject.Properties | ForEach-Object { "$($_.Name) $($_.Value)" })
        $ui.Excluded.Text = if ($excluded.Count) { '未纳入分组  ·  ' + ($excluded -join '，') } else { '' }
        Set-UpscaleSelection $ui -Recommend
    }
    if (!$ui.Poll -and !$ui.Command) { $ui.Poll = Send-Local $ui.Port '/api/upscale/status' $null 3500 }
}

function Show-Upscale {
    if (!$session.Service.Upscale) {
        $null = [Windows.Forms.MessageBox]::Show($form, '当前后台尚未加载大图高清化。请在控制台点「重启」，再打开此工具。', '大图高清化')
        return
    }
    $dialog = [Windows.Forms.Form]::new()
    $dialog.Text = '大图高清化'
    $dialog.Font = $form.Font
    $dialog.Icon = $form.Icon
    $dialog.AutoScaleMode = 'Dpi'
    $dialog.ClientSize = [Drawing.Size]::new(620, 559)
    $dialog.FormBorderStyle = 'FixedDialog'
    $dialog.MaximizeBox = $false
    $dialog.MinimizeBox = $false
    $dialog.StartPosition = 'CenterParent'
    $dialog.BackColor = $form.BackColor
    $dialog.ForeColor = $form.ForeColor
    $ui = @{ Port = $session.Service.Port; Job = $null; Scan = $null; Poll = $null; Command = $null }
    $ui.Engine = Add-Label '正在检查高清化组件…' 20 16 578 26 11 $true $dialog
    $ui.Install = Add-Button '一键安装组件' 20 45 136 { Invoke-UpscaleAction $ui 'install' @{} }.GetNewClosure() $dialog
    $ui.Detect = Add-Button '检测此电脑' 166 45 124 { Invoke-UpscaleAction $ui 'detect' @{} }.GetNewClosure() $dialog
    $ui.Folder = Add-Button '选择已有目录' 300 45 140 {
        $picker = [Windows.Forms.FolderBrowserDialog]::new()
        $picker.Description = '选择 Upscayl 2.15.0 安装目录或其 resources 目录'
        $picker.ShowNewFolderButton = $false
        try {
            if ($picker.ShowDialog($dialog) -eq 'OK') { Invoke-UpscaleAction $ui 'detect' @{ folder = $picker.SelectedPath } }
        } finally { $picker.Dispose() }
    }.GetNewClosure() $dialog
    $null = Add-Label '沉浸式大图分组' 20 108 265 30 13 $true $dialog
    $ui.Refresh = Add-Button '刷新分组' 494 96 106 {
        $ui.Scan = Send-Local $ui.Port '/api/upscale/catalog'
        Set-UpscaleSelection $ui
    }.GetNewClosure() $dialog
    $ui.Groups = [Windows.Forms.ListView]::new()
    $ui.Groups.AccessibleName = '沉浸式大图分辨率分组'
    $ui.Groups.SetBounds(20, 141, 580, 174)
    $ui.Groups.View = 'Details'
    $ui.Groups.FullRowSelect = $true
    $ui.Groups.MultiSelect = $false
    $ui.Groups.HideSelection = $false
    $ui.Groups.HeaderStyle = 'Nonclickable'
    $null = $ui.Groups.Columns.Add('全选分组', 154)
    $null = $ui.Groups.Columns.Add('原图高度（px）', 154)
    $null = $ui.Groups.Columns.Add('张数', 92)
    $null = $ui.Groups.Columns.Add('推荐高度', 145)
    $dialog.Controls.Add($ui.Groups)
    $ui.Excluded = Add-Label '' 20 319 580 23 9 $false $dialog
    $null = Add-Label '目标高度（px）' 20 353 109 26 10 $false $dialog
    $ui.Target = [Windows.Forms.ComboBox]::new()
    $ui.Target.AccessibleName = '目标高度（像素）'
    $ui.Target.DropDownStyle = 'DropDownList'
    $ui.Target.SetBounds(134, 349, 107, 30)
    $ui.Target.Items.AddRange([object[]]@('1080','1440','2160','2880'))
    $dialog.Controls.Add($ui.Target)
    $ui.Summary = Add-Label '正在统计图片…' 20 386 580 26 10 $false $dialog
    $ui.Start = Add-Button '整组高清化' 465 346 135 {
        $group = $ui.Groups.SelectedItems[0].Tag
        Invoke-UpscaleAction $ui 'start' @{ group = $group.id; height = [int]$ui.Target.SelectedItem; token = $group.token }
    }.GetNewClosure() $dialog
    $ui.Start.BackColor = $open.BackColor
    $ui.Start.ForeColor = $open.ForeColor
    $ui.Progress = [Windows.Forms.ProgressBar]::new()
    $ui.Progress.SetBounds(20, 424, 580, 14)
    $dialog.Controls.Add($ui.Progress)
    $ui.Status = Add-Label '' 20 448 580 48 10 $false $dialog
    $ui.Cancel = Add-Button '取消本批' 20 503 110 { Invoke-UpscaleAction $ui 'cancel' @{} }.GetNewClosure() $dialog
    $ui.Details = Add-Button '失败明细' 140 503 110 {
        $details = [Windows.Forms.Form]::new()
        $details.Text = '高清化失败明细'
        $details.StartPosition = 'CenterParent'
        $details.Size = [Drawing.Size]::new(600, 350)
        $box = [Windows.Forms.TextBox]::new()
        $box.Multiline = $true
        $box.ReadOnly = $true
        $box.ScrollBars = 'Vertical'
        $box.Dock = 'Fill'
        $box.Text = $ui.Job.issues -join [Environment]::NewLine
        $details.Controls.Add($box)
        try { $null = $details.ShowDialog($dialog) } finally { $details.Dispose() }
    }.GetNewClosure() $dialog
    $null = Add-Button '关闭' 494 503 106 { $dialog.Close() }.GetNewClosure() $dialog
    $ui.Groups.Add_SelectedIndexChanged({ Set-UpscaleSelection $ui -Recommend }.GetNewClosure())
    $ui.Target.Add_SelectedIndexChanged({ Set-UpscaleSelection $ui }.GetNewClosure())
    Set-UpscaleSelection $ui
    $ui.Scan = Send-Local $ui.Port '/api/upscale/catalog'
    $ui.Poll = Send-Local $ui.Port '/api/upscale/status'
    $poll = [Windows.Forms.Timer]::new()
    $poll.Interval = 500
    $poll.Add_Tick({
        try { Read-UpscaleDialog $ui }
        catch { $ui.Status.Text = $_.Exception.Message; Set-UpscaleSelection $ui }
    }.GetNewClosure())
    $poll.Start()
    try { $null = $dialog.ShowDialog($form) }
    finally {
        $poll.Stop()
        $poll.Dispose()
        foreach ($pending in @($ui.Scan, $ui.Poll, $ui.Command)) {
            if ($pending) {
                $pending.Cancel.Cancel()
                try { $null = Receive-Local $pending } catch { }
            }
        }
        $dialog.Dispose()
    }
}

$null = Add-Label '娱乐档案' 24 20 220 36 19 $true
$versionText = Add-Label '' 302 24 274 36 9
$versionText.TextAlign = 'TopRight'
$statusText = Add-Label '正在检查服务…' 24 73 552 28 15 $true
$messageText = Add-Label '' 24 108 552 43
$start = Add-Button '启动' 24 153 100 { $session.OpenWhenReady = !$env:GRDAG_NO_BROWSER; Start-Archive }
$open = Add-Button '打开档案网页' 136 153 134 { Open-Archive }
$open.BackColor = [Drawing.Color]::FromArgb(28, 92, 180)
$open.ForeColor = [Drawing.Color]::White
$restart = Add-Button '重启' 282 153 88 { Stop-Archive 'restart' }
$stop = Add-Button '停止' 382 153 88 { Stop-Archive }
$upscale = Add-Button '大图高清化' 482 153 96 { Show-Upscale }
Add-Divider 208
$null = Add-Label '程序更新' 24 224 170 26 12 $true
$updateText = Add-Label '' 24 257 552 44
$check = Add-Button '检查更新' 24 304 112 {
    $session.Release = $null
    $session.UpdateNote = '正在检查正式版…'
    $session.Network = Send-Local $session.Service.Port '/api/update/check'
    $session.Network.Action = 'check'
    $session.Network.Instance = $session.Service.Instance
}
$install = Add-Button '安装更新' 148 304 112 {
    if (!(Ask "安装 $($session.Release.version) 并重启？请先保存网页中的编辑。")) { return }
    $body = @{ version = $session.Release.version; sha256 = $session.Release.sha256 }
    $session.Release = $null
    $session.UpdateNote = '正在准备更新…'
    $session.Network = Send-Local $session.Service.Port '/api/update/install' $body
    $session.Network.Action = 'install'
}
$notes = Add-Button '查看更新说明' 272 304 134 {
    $details = [string]$session.Release.notes
    if (!$details.Trim()) { $details = '该版本没有附带更新说明。' }
    $null = [Windows.Forms.MessageBox]::Show($form, $details, '更新说明')
}
Add-Divider 360
$null = Add-Button '项目目录' 24 376 112 { Open-Folder $project }
$null = Add-Button '备份目录' 148 376 112 { Open-Folder (Join-Path $project 'backups') }
$null = Add-Button '日志目录' 272 376 112 { Open-Folder $logs }
$null = Add-Button '复制诊断' 396 376 112 {
    $report = @($statusText.Text, $messageText.Text, $versionText.Text, $updateText.Text, "项目目录  $project")
    if ($session.Service) { $report += "地址  $(Get-Address $session.Service.Port)    进程  $($session.Service.Process.Id)" }
    [Windows.Forms.Clipboard]::SetText(($report -join [Environment]::NewLine))
}
$force = Add-Button '强制结束后台' 24 428 142 { Stop-Archive $session.AfterStop -Force }
$force.Visible = $false
$closeLabel = Add-Label '关闭窗口时停止服务' 330 438 246 24 9
$closeLabel.TextAlign = 'TopRight'
$form.AcceptButton = $open

function Update-Window {
    if ($activate.WaitOne(0)) {
        if ($form.WindowState -eq 'Minimized') { $form.WindowState = 'Normal' }
        $form.Activate()
    }
    Refresh-Service
    Receive-Update
    $update = Get-UpdateStatus
    $state = $update.State
    if ($session.Launch -and $session.Launch.HasExited) {
        if (!$session.Service -and !$update.Active -and !$session.StopAt) {
            $session.Issue = "服务未能启动（退出代码 $($session.Launch.ExitCode)）。请查看日志或重试。"
            $session.OpenWhenReady = $false
        }
        $session.Launch.Dispose()
        $session.Launch = $null
    }
    if ($session.StopAt -and !$session.Service -and !$session.Launch -and !$update.Active) {
        $after = $session.AfterStop
        $session.StopAt = $null
        $session.AfterStop = ''
        $session.Issue = ''
        if ($after -eq 'exit') { $session.MayClose = $true; $form.Close(); return }
        if ($after -eq 'restart') { Start-Archive }
    }
    $startupTimedOut = !$session.Service.Verified -and $session.Launch -and
                       ([DateTime]::Now - $session.Launch.StartTime).TotalSeconds -gt 12
    if ($session.CloseWhenReady -and !$update.Active) {
        if ($session.Service.Verified) {
            $session.CloseWhenReady = $false
            Stop-Archive 'exit'
        } elseif ($startupTimedOut) {
            $session.CloseWhenReady = $false
            Stop-Archive 'exit' -Force
        } elseif (!$session.Launch -and !$session.Service) {
            $session.MayClose = $true
            $form.Close()
            return
        }
    }
    if ($session.Live -and $session.OpenWhenReady -and !$update.Active -and !$session.StopAt) {
        $session.OpenWhenReady = $false
        Open-Archive
    }
    $disk = Get-DiskVersion
    $running = if ($session.Service.Verified) { $session.Service.Version } else { '' }
    $versionText.Text = if ($running -and $running -ne $disk) { "运行 $running  ·  磁盘 $disk" } else { "版本 $disk" }
    $messageText.Text = if ($session.Issue) { $session.Issue } elseif ($running -and $running -ne $disk) { '程序文件已更新。重启服务以加载新版本。' } else { '' }
    $statusText.ForeColor = [Drawing.Color]::FromArgb(27, 35, 46)
    $timedOut = $session.StopAt -and ([DateTime]::UtcNow - $session.StopAt).TotalSeconds -gt 12
    if ($update.Active) { $statusText.Text = '正在更新' }
    elseif ($timedOut) { $statusText.Text = '仍在等待服务停止'; $messageText.Text = '后台长时间无响应时，可强制结束。' }
    elseif ($session.StopAt) { $statusText.Text = '正在停止服务' }
    elseif ($startupTimedOut) { $statusText.Text = '服务启动超时'; $messageText.Text = '可结束本次启动，再查看日志或重试。' }
    elseif ($session.Live) {
        $statusText.Text = if ($session.Service.Stop) { '服务正在运行' } else { '旧版后台正在运行' }
        $statusText.ForeColor = [Drawing.Color]::FromArgb(17, 112, 77)
    } elseif ($session.Service.Verified) { $statusText.Text = '后台暂未响应' }
    elseif ($session.Service -or $session.Launch) { $statusText.Text = '正在启动服务' }
    elseif ($session.Issue) { $statusText.Text = '需要处理'; $statusText.ForeColor = [Drawing.Color]::FromArgb(165, 52, 44) }
    else { $statusText.Text = '服务已停止' }
    if ($state.job -and $state.phase -in @('installed', 'rolled-back', 'failed')) {
        $updateKey = "$($state.job)/$($state.phase)"
        if ($session.LastUpdate -ne $updateKey) {
            $session.LastUpdate = $updateKey
            if (!$session.Network) { $session.UpdateNote = $state.message }
        }
    }
    $updateText.Text = if ($update.Active) { [string]$state.message } else { $session.UpdateNote }
    $busy = $update.Active -or $session.Network -or $session.StopAt
    $start.Enabled = !$busy -and !$session.Service -and !$session.Launch
    $open.Enabled = $session.Live -and !$update.Active -and !$session.StopAt
    $upscale.Enabled = $open.Enabled
    $stop.Enabled = !$busy -and [bool]$session.Service.Verified
    $restart.Enabled = $stop.Enabled
    $check.Enabled = $session.Live -and !$busy -and $running -eq $disk -and [bool]$session.Service.Stop
    $install.Enabled = $check.Enabled -and [bool]$session.Release -and $session.ReleaseFor -eq $session.Service.Instance
    $notes.Enabled = $install.Enabled
    $force.Visible = !$update.Active -and !$session.Network -and
                     ($startupTimedOut -or ($session.Service.Verified -and ($timedOut -or (!$session.Live -and !$session.StopAt))))
}

$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 420
$timer.Add_Tick({
    $timer.Stop()
    try {
        Update-Window
        if ($session.DiscoverOnOpen -and !$session.MayClose -and !$session.StopAt -and
            (!$session.Service -or $session.Service.Verified) -and !(Get-UpdateStatus).Active) {
            $session.DiscoverOnOpen = $false
            Start-Archive -DiscoverOnly:$NoAutoStart
        }
    } catch { $session.Issue = $_.Exception.Message; $messageText.Text = $session.Issue }
    finally { if (!$session.MayClose) { $timer.Start() } }
})
$form.Add_Shown({ $timer.Start() })
$form.Add_FormClosing({
    param($sender, $eventArgs)
    if ($session.MayClose) { return }
    if ((Get-UpdateStatus).Active -or $session.Network) {
        $eventArgs.Cancel = $true
        $messageText.Text = '正在完成更新操作，请稍候。'
    } elseif ($session.StopAt) {
        $eventArgs.Cancel = $true
        $session.AfterStop = 'exit'
    } elseif ($session.Service.Verified) {
        $eventArgs.Cancel = $true
        try { Stop-Archive 'exit' }
        catch { $session.Issue = $_.Exception.Message }
    } elseif ($session.Launch -or $session.Service) {
        $eventArgs.Cancel = $true
        $session.CloseWhenReady = $true
        $session.OpenWhenReady = $false
        $messageText.Text = '正在等待后台启动完成。'
    }
})
try { [Windows.Forms.Application]::Run($form) }
finally {
    $timer.Dispose()
    $http.Dispose()
    if ($session.Service) { $session.Service.Process.Dispose() }
    if ($session.Launch) { $session.Launch.Dispose() }
    $activate.Dispose()
    $mutex.ReleaseMutex()
    $mutex.Dispose()
    $form.Dispose()
    if ($appIcon) { $appIcon.Dispose() }
}
