param(
    [string]$ApiKey,
    [string]$FeishuWebhook,
    [string]$FeishuSecret,
    [switch]$Cli,
    [switch]$SaveOnly,
    [switch]$SelfTest
)

# =============================================================================
# Insight Workbench 配置向导（Windows）
#
# 双击 setup-and-start.bat 打开窗口：填入大模型 API Key / 飞书群机器人 Webhook（选填）/
# 飞书签名密钥（选填）→ 保存到本机 .env（不会进入 Git 或压缩包）→ 重启后端并启动项目。
#
# 也支持命令行（自动化 / 测试）：
#   powershell -File scripts\setup-wizard.ps1 -ApiKey "sk-..." -FeishuWebhook "https://..." -FeishuSecret "" -SaveOnly
# =============================================================================

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$EnvPath = Join-Path $Root '.env'
$ExamplePath = Join-Path $Root '.env.example'
$script:WizAction = ''

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

# ------------------------------------------------------------------ .env 读写
function New-RandomHex([int]$ByteCount) {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $buf = New-Object byte[] $ByteCount
    $rng.GetBytes($buf)
    $rng.Dispose()
    return (-join ($buf | ForEach-Object { $_.ToString('x2') }))
}

function Ensure-EnvFile {
    if (-not (Test-Path $EnvPath)) {
        Copy-Item -LiteralPath $ExamplePath -Destination $EnvPath
        return $true
    }
    return $false
}

function Read-EnvMap {
    $map = @{}
    if (-not (Test-Path $EnvPath)) { return $map }
    foreach ($line in [System.IO.File]::ReadAllLines($EnvPath, [System.Text.Encoding]::UTF8)) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') {
            $v = $Matches[2].Trim()
            if ($v.Length -ge 2 -and $v.StartsWith('"') -and $v.EndsWith('"')) {
                $v = $v.Substring(1, $v.Length - 2)
            }
            $map[$Matches[1]] = $v
        }
    }
    return $map
}

function Format-EnvValue([string]$Value) {
    if ($Value -match '[\s#"]') {
        return '"' + ($Value -replace '"', '\"') + '"'
    }
    return $Value
}

function Set-EnvValues {
    param([System.Collections.IDictionary]$Updates)
    $lines = New-Object System.Collections.Generic.List[string]
    if (Test-Path $EnvPath) {
        foreach ($l in [System.IO.File]::ReadAllLines($EnvPath, [System.Text.Encoding]::UTF8)) {
            $lines.Add($l)
        }
    }
    foreach ($key in $Updates.Keys) {
        $newLine = [string]$key + '=' + (Format-EnvValue ([string]$Updates[$key]))
        $found = $false
        for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($lines[$i] -match ('^' + [regex]::Escape([string]$key) + '=')) {
                $lines[$i] = $newLine
                $found = $true
                break
            }
        }
        if (-not $found) { $lines.Add($newLine) }
    }
    while ($lines.Count -gt 0 -and [string]::IsNullOrWhiteSpace($lines[$lines.Count - 1])) {
        $lines.RemoveAt($lines.Count - 1)
    }
    [System.IO.File]::WriteAllLines($EnvPath, $lines, (New-Object System.Text.UTF8Encoding($false)))
}

function Apply-Settings {
    param([string]$ApiKeyValue, [string]$WebhookValue, [string]$SecretValue)
    $ApiKeyValue = ([string]$ApiKeyValue).Trim()
    $WebhookValue = ([string]$WebhookValue).Trim()
    $SecretValue = ([string]$SecretValue).Trim()

    $created = Ensure-EnvFile
    $current = Read-EnvMap
    $updates = [ordered]@{}

    # 占位值 / 缺失时自动生成强随机值（首次运行的接收方无需手动改这两项）
    $secretKey = [string]$current['SECRET_KEY']
    if ([string]::IsNullOrWhiteSpace($secretKey) -or $secretKey -match '^(change-me|dev-only)') {
        $updates['SECRET_KEY'] = New-RandomHex 32
    }
    $pg = [string]$current['POSTGRES_PASSWORD']
    if ([string]::IsNullOrWhiteSpace($pg) -or $pg -match '^change-me') {
        $updates['POSTGRES_PASSWORD'] = New-RandomHex 12
    }

    $updates['LLM_API_KEY'] = $ApiKeyValue
    $updates['FEISHU_WEBHOOK_URL'] = $WebhookValue
    if ($WebhookValue) { $updates['FEISHU_SECRET'] = $SecretValue } else { $updates['FEISHU_SECRET'] = '' }

    # 通知渠道按已配置的 Webhook 自动推导：飞书 / 企微 / 控制台
    $wecom = ([string]$current['WECOM_WEBHOOK_URL']).Trim()
    $channels = @()
    if ($WebhookValue) { $channels += 'feishu' }
    if ($wecom) { $channels += 'wecom' }
    $channels += 'console'
    $updates['NOTIFY_CHANNELS'] = ($channels -join ',')

    Set-EnvValues -Updates $updates
    return [pscustomobject]@{
        Created      = $created
        ApiKeySet    = [bool]$ApiKeyValue
        FeishuSet    = [bool]$WebhookValue
        Channels     = ($channels -join ',')
        SecretKeyNew = $updates.Contains('SECRET_KEY')
    }
}

# ------------------------------------------------------------------ 重启前的旧进程清理
# 保存新配置后，停掉仍在用旧环境变量运行的 api / worker（连同它们的 IW-* 窗口），
# 随后由 start-local.ps1 用新配置重新拉起；前端开发服务器无需重启。
function Stop-RunningBackend {
    $stopped = 0
    try {
        $targets = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -match '^python' -and $_.CommandLine -and ($_.CommandLine -match 'uvicorn\s+app\.main:app' -or $_.CommandLine -match '-m\s+app\.worker')
        }
        foreach ($p in $targets) {
            $parent = $null
            try {
                $parent = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p.ParentProcessId) -ErrorAction SilentlyContinue
            } catch { }
            Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
            if ($parent -and $parent.Name -match 'cmd\.exe' -and $parent.CommandLine -match 'title IW-') {
                Stop-Process -Id $parent.ProcessId -Force -ErrorAction SilentlyContinue
            }
            $stopped++
        }
    } catch { }
    if ($stopped -gt 0) {
        Write-Host ('[setup] 已停止旧的 {0} 个后端/worker 进程，使新配置生效' -f $stopped)
        Start-Sleep -Milliseconds 1000
    }
}

# ------------------------------------------------------------------ WinForms 控件辅助
function New-WizLabel {
    param([string]$Text, [int]$X, [int]$Y, [int]$W, [int]$H, [double]$Size = 9.5, [bool]$Bold = $false, [string]$Hex = '')
    $l = New-Object System.Windows.Forms.Label
    $l.Text = $Text
    $l.Location = New-Object System.Drawing.Point($X, $Y)
    $l.Size = New-Object System.Drawing.Size($W, $H)
    $style = [System.Drawing.FontStyle]::Regular
    if ($Bold) { $style = [System.Drawing.FontStyle]::Bold }
    $l.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', [float]$Size, $style)
    if ($Hex -ne '') { $l.ForeColor = [System.Drawing.ColorTranslator]::FromHtml($Hex) }
    return $l
}

function New-WizText {
    param([int]$X, [int]$Y, [int]$W, [string]$Value = '', [bool]$Password = $false)
    $t = New-Object System.Windows.Forms.TextBox
    $t.Location = New-Object System.Drawing.Point($X, $Y)
    $t.Size = New-Object System.Drawing.Size($W, 26)
    $t.Text = $Value
    if ($Password) { $t.UseSystemPasswordChar = $true }
    return $t
}

function Test-WizardInput {
    $webhook = $script:WizWebhook.Text.Trim()
    if ($webhook -and $webhook -notmatch '^https?://') {
        [System.Windows.Forms.MessageBox]::Show(
            '飞书 Webhook 应以 https:// 开头，请检查是否复制完整。',
            '请检查输入',
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Warning) | Out-Null
        $script:WizWebhook.Focus()
        return $false
    }
    return $true
}

function Show-Wizard {
    param([switch]$NoShow)

    [System.Windows.Forms.Application]::EnableVisualStyles()
    $current = Read-EnvMap
    $existingKey = [string]$current['LLM_API_KEY']
    if ($existingKey -match '^sk-your-key') { $existingKey = '' }
    $baseUrl = [string]$current['LLM_BASE_URL']
    if (-not $baseUrl) { $baseUrl = 'https://api.deepseek.com/v1' }
    $modelName = [string]$current['LLM_DEFAULT_MODEL']
    if (-not $modelName) { $modelName = 'deepseek-flash' }

    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'Insight Workbench · 配置向导'
    $form.ClientSize = New-Object System.Drawing.Size(600, 460)
    $form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
    $form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
    $form.MaximizeBox = $false
    $form.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.5)
    $form.BackColor = [System.Drawing.ColorTranslator]::FromHtml('#F4F6F9')

    $gray = '#667085'
    $lblHead = New-WizLabel -Text '首次配置：填入一次，保存到本地 .env' -X 24 -Y 18 -W 552 -H 30 -Size 13.5 -Bold $true
    $lblSub = New-WizLabel -Text '配置只写入本机 .env（不会进入 Git 仓库或压缩包）；之后日常启动双击 start-local.bat 即可。' -X 24 -Y 50 -W 552 -H 22 -Size 9 -Hex $gray

    $lblApi = New-WizLabel -Text '大模型 API Key（DeepSeek 等，sk- 开头）' -X 24 -Y 90 -W 400 -H 22 -Bold $true
    $txtApi = New-WizText -X 24 -Y 114 -W 440 -Value $existingKey -Password $true
    $chkShow = New-Object System.Windows.Forms.CheckBox
    $chkShow.Text = '显示密钥'
    $chkShow.Location = New-Object System.Drawing.Point(474, 116)
    $chkShow.Size = New-Object System.Drawing.Size(90, 24)
    $lblApiHint = New-WizLabel -Text '留空也可以保存：聊天暂不可用、日报自动回退模板；之后再次双击本程序即可修改。' -X 24 -Y 144 -W 552 -H 20 -Size 8.5 -Hex $gray
    $lblEndpoint = New-WizLabel -Text ("接口地址 {0} · 默认模型 {1}（如需更换服务商，可在 .env 中改 LLM_BASE_URL / LLM_MODELS）" -f $baseUrl, $modelName) -X 24 -Y 166 -W 552 -H 20 -Size 8.5 -Hex $gray

    $lblFeishu = New-WizLabel -Text '飞书群机器人 Webhook（选填）' -X 24 -Y 204 -W 400 -H 22 -Bold $true
    $txtWebhook = New-WizText -X 24 -Y 228 -W 552 -Value ([string]$current['FEISHU_WEBHOOK_URL'])
    $lblFeishuHint = New-WizLabel -Text '飞书群 → 设置 → 群机器人 → 添加自定义机器人 → 复制 Webhook 地址（https://open.feishu.cn/open-apis/bot/v2/hook/...）' -X 24 -Y 258 -W 552 -H 20 -Size 8.5 -Hex $gray

    $lblSecret = New-WizLabel -Text '飞书签名密钥（选填，仅当机器人开启了“签名校验”时填写）' -X 24 -Y 292 -W 520 -H 22 -Bold $true
    $txtSecret = New-WizText -X 24 -Y 316 -W 552 -Value ([string]$current['FEISHU_SECRET']) -Password $true

    $lblNote = New-WizLabel -Text '未填飞书 Webhook 时通知只写入控制台日志；填了会自动启用飞书渠道。若 SECRET_KEY / 数据库密码仍是占位值，保存时会自动生成随机强值。' -X 24 -Y 352 -W 552 -H 40 -Size 8.5 -Hex $gray

    $btnStart = New-Object System.Windows.Forms.Button
    $btnStart.Text = '保存并启动'
    $btnStart.Location = New-Object System.Drawing.Point(444, 408)
    $btnStart.Size = New-Object System.Drawing.Size(132, 34)
    $btnStart.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $btnStart.FlatAppearance.BorderSize = 0
    $btnStart.BackColor = [System.Drawing.ColorTranslator]::FromHtml('#257DE0')
    $btnStart.ForeColor = [System.Drawing.Color]::White
    $btnStart.Cursor = [System.Windows.Forms.Cursors]::Hand

    $btnSave = New-Object System.Windows.Forms.Button
    $btnSave.Text = '仅保存'
    $btnSave.Location = New-Object System.Drawing.Point(342, 408)
    $btnSave.Size = New-Object System.Drawing.Size(92, 34)
    $btnSave.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $btnSave.BackColor = [System.Drawing.Color]::White
    $btnSave.Cursor = [System.Windows.Forms.Cursors]::Hand

    $btnCancel = New-Object System.Windows.Forms.Button
    $btnCancel.Text = '取消'
    $btnCancel.Location = New-Object System.Drawing.Point(252, 408)
    $btnCancel.Size = New-Object System.Drawing.Size(80, 34)
    $btnCancel.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $btnCancel.BackColor = [System.Drawing.Color]::White
    $btnCancel.Cursor = [System.Windows.Forms.Cursors]::Hand

    foreach ($c in @($lblHead, $lblSub, $lblApi, $txtApi, $chkShow, $lblApiHint, $lblEndpoint, $lblFeishu, $txtWebhook, $lblFeishuHint, $lblSecret, $txtSecret, $lblNote, $btnStart, $btnSave, $btnCancel)) {
        $form.Controls.Add($c)
    }
    $form.AcceptButton = $btnStart
    $form.CancelButton = $btnCancel

    # 事件处理器在 script 作用域读写控件引用，避免函数局部作用域问题
    $script:WizForm = $form
    $script:WizApi = $txtApi
    $script:WizWebhook = $txtWebhook
    $script:WizSecret = $txtSecret
    $script:WizChkShow = $chkShow
    $script:WizAction = ''

    $chkShow.Add_CheckedChanged({ $script:WizApi.UseSystemPasswordChar = -not $script:WizChkShow.Checked })
    $btnCancel.Add_Click({ $script:WizAction = 'cancel'; $script:WizForm.Close() })
    $btnSave.Add_Click({
        if (Test-WizardInput) { $script:WizAction = 'save'; $script:WizForm.Close() }
    })
    $btnStart.Add_Click({
        if (Test-WizardInput) { $script:WizAction = 'start'; $script:WizForm.Close() }
    })

    if ($NoShow) {
        $form.Dispose()
        return [pscustomobject]@{ Action = 'selftest'; ApiKey = ''; Webhook = ''; Secret = '' }
    }

    [void]$form.ShowDialog()
    $result = [pscustomobject]@{
        Action  = $script:WizAction
        ApiKey  = $script:WizApi.Text
        Webhook = $script:WizWebhook.Text
        Secret  = $script:WizSecret.Text
    }
    $form.Dispose()
    return $result
}

# =============================================================================
# 主流程
# =============================================================================
if ($SelfTest) {
    $null = Show-Wizard -NoShow
    Write-Host '[selftest] wizard form built and disposed OK'
    exit 0
}

$cliMode = $Cli -or $PSBoundParameters.ContainsKey('ApiKey') -or $PSBoundParameters.ContainsKey('FeishuWebhook') -or $PSBoundParameters.ContainsKey('FeishuSecret')
$action = 'cancel'

if ($cliMode) {
    $current = @{}
    if (Test-Path $EnvPath) { $current = Read-EnvMap }
    $apiVal = if ($PSBoundParameters.ContainsKey('ApiKey')) { [string]$ApiKey } else { [string]$current['LLM_API_KEY'] }
    $webVal = if ($PSBoundParameters.ContainsKey('FeishuWebhook')) { [string]$FeishuWebhook } else { [string]$current['FEISHU_WEBHOOK_URL'] }
    $secVal = if ($PSBoundParameters.ContainsKey('FeishuSecret')) { [string]$FeishuSecret } else { [string]$current['FEISHU_SECRET'] }
    $webVal = $webVal.Trim()
    if ($webVal -and $webVal -notmatch '^https?://') {
        Write-Host '[setup] 错误：飞书 Webhook 必须以 http(s):// 开头'
        exit 2
    }
    $summary = Apply-Settings -ApiKeyValue $apiVal -WebhookValue $webVal -SecretValue $secVal
    if ($SaveOnly) { $action = 'save' } else { $action = 'start' }
    Write-Host ('[setup] saved .env | created={0} api_key_set={1} feishu={2} channels={3} secret_key_generated={4}' -f $summary.Created, $summary.ApiKeySet, $summary.FeishuSet, $summary.Channels, $summary.SecretKeyNew)
} else {
    $wiz = Show-Wizard
    if ($wiz.Action -eq '' -or $wiz.Action -eq 'cancel') {
        Write-Host '[setup] 已取消，未修改 .env'
        exit 0
    }
    $summary = Apply-Settings -ApiKeyValue $wiz.ApiKey -WebhookValue $wiz.Webhook -SecretValue $wiz.Secret
    $apiText = '未填写'
    if ($summary.ApiKeySet) { $apiText = '已填写' }
    $feishuText = '未填写'
    if ($summary.FeishuSet) { $feishuText = '已填写' }
    Write-Host ('[setup] 已保存到 .env：大模型 API Key {0} | 飞书 Webhook {1} | 通知渠道 {2}' -f $apiText, $feishuText, $summary.Channels)
    if ($summary.Created) { Write-Host '[setup] 已从 .env.example 生成 .env，并自动补全了 SECRET_KEY / POSTGRES_PASSWORD' }
    $action = $wiz.Action
}

if ($action -eq 'start') {
    Stop-RunningBackend
    & (Join-Path $PSScriptRoot 'start-local.ps1')
    exit $LASTEXITCODE
}

Write-Host '[setup] 已保存。之后双击 setup-and-start.bat 或 start-local.bat 即可启动。'
if (-not $cliMode) { Read-Host '按回车键关闭本窗口' | Out-Null }
exit 0
