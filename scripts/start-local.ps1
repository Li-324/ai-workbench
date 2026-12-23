param(
    [switch]$NoPause,
    [switch]$NoBrowser
)

# Insight Workbench 本地一键启动（Windows PowerShell 5.1+）
# 首次运行自动：创建 .venv 并安装后端依赖、安装前端依赖；然后启动 后端 API(8000) → worker → 前端 Vite(5173) 并打开浏览器
# 可重复执行：已运行的组件会自动跳过

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Test-Url([string]$Url, [int]$TimeoutSec = 2) {
    try {
        $null = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return $true
    } catch {
        return $false
    }
}

function Wait-Url([string]$Url, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Url $Url) { return $true }
        Start-Sleep -Milliseconds 800
    }
    return $false
}

function Pause-IfNeeded {
    if (-not $NoPause) { Read-Host '按回车键关闭本窗口' | Out-Null }
}

Write-Host '=================================================='
Write-Host '  Insight Workbench 本地一键启动（Windows）'
Write-Host '=================================================='

# ---------- 0) 环境自检 / 自动准备 ----------
$python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Host '[提示] 未找到 .venv，自动创建虚拟环境并安装后端依赖（首次约 1-3 分钟）...' -ForegroundColor Yellow
    $created = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -m venv .venv 2>$null
        if ($LASTEXITCODE -ne 0) { & py -3 -m venv .venv 2>$null }
        if (Test-Path $python) { $created = $true }
    }
    if (-not $created -and (Get-Command python -ErrorAction SilentlyContinue)) {
        & python -m venv .venv
        if (Test-Path $python) { $created = $true }
    }
    if (-not $created) {
        Write-Host '[错误] 未找到可用的 Python（推荐 3.12）。请先安装：https://www.python.org/downloads/ （安装时勾选 Add python.exe to PATH）' -ForegroundColor Red
        Pause-IfNeeded
        exit 1
    }
    & $python -m pip install --disable-pip-version-check -q -r backend/requirements.txt
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] 安装后端依赖失败，请检查网络后重试。' -ForegroundColor Red
        Pause-IfNeeded
        exit 1
    }
}

$frontendDir = Join-Path $Root 'frontend'
if (-not (Test-Path (Join-Path $frontendDir 'node_modules'))) {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        Write-Host '[错误] 未找到 Node.js / npm（需要 Node 20.19+ 或 22.12+）。请先安装：https://nodejs.org/' -ForegroundColor Red
        Pause-IfNeeded
        exit 1
    }
    Write-Host '[提示] 首次运行，安装前端依赖（可能需要几分钟）...' -ForegroundColor Yellow
    Push-Location $frontendDir
    & npm install --no-audit --no-fund
    Pop-Location
}

# 首次运行若没有 .env，从模板复制一份（之后请填写 LLM_API_KEY 等）
if (-not (Test-Path (Join-Path $Root '.env'))) {
    Copy-Item (Join-Path $Root '.env.example') (Join-Path $Root '.env')
    Write-Host '[提示] 已从 .env.example 生成 .env：未填 LLM_API_KEY 时聊天不可用、日报自动回退模板；填上后即可使用大模型。' -ForegroundColor Yellow
}

# 子进程（uvicorn / worker）继承这两个环境变量
$env:PYTHONPATH = 'backend'
$env:PYTHONIOENCODING = 'utf-8'

Write-Host ''
Write-Host '[1/5] 检查/初始化演示数据（幂等）...'
& $python -m app.seed
if ($LASTEXITCODE -ne 0) {
    Write-Host '[错误] 数据初始化失败（app.seed），请查看上方报错。' -ForegroundColor Red
    Pause-IfNeeded
    exit 1
}

Write-Host ''
Write-Host '[2/5] 启动后端 API（http://127.0.0.1:8000）...'
if (Test-Url 'http://127.0.0.1:8000/health') {
    Write-Host '      后端已在运行，跳过启动'
} else {
    Start-Process -FilePath 'cmd.exe' -WorkingDirectory $Root -ArgumentList '/k', 'title IW-backend 8000 && .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000'
}
if (-not (Wait-Url 'http://127.0.0.1:8000/health' 45)) {
    Write-Host '[错误] 后端 45 秒内未就绪，请查看 "IW-backend" 窗口中的报错。' -ForegroundColor Red
    Pause-IfNeeded
    exit 1
}
Write-Host '      后端已就绪'

Write-Host ''
Write-Host '[3/5] 启动定时任务 worker（心跳 / 巡检 / 每日报表）...'
$workerOk = $false
try {
    $ready = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/ready' -TimeoutSec 3
    $workerOk = [bool]$ready.checks.worker.ok
} catch { }
if ($workerOk) {
    Write-Host '      worker 心跳正常，跳过启动'
} else {
    Start-Process -FilePath 'cmd.exe' -WorkingDirectory $Root -ArgumentList '/k', 'title IW-worker && .venv\Scripts\python.exe -m app.worker'
}

Write-Host ''
Write-Host '[4/5] 启动前端开发服务器（http://127.0.0.1:5173）...'
if (Test-Url 'http://127.0.0.1:5173/') {
    Write-Host '      前端已在运行，跳过启动'
} else {
    Start-Process -FilePath 'cmd.exe' -WorkingDirectory $frontendDir -ArgumentList '/k', 'title IW-frontend 5173 && npm run dev -- --host 127.0.0.1 --port 5173'
}

Write-Host ''
Write-Host '[5/5] 等待前端就绪...'
if (-not (Wait-Url 'http://127.0.0.1:5173/' 60)) {
    Write-Host '[错误] 前端 60 秒内未就绪，请查看 "IW-frontend" 窗口中的报错。' -ForegroundColor Red
    Pause-IfNeeded
    exit 1
}

Write-Host ''
Write-Host '=================================================='
Write-Host '  启动完成'
Write-Host '  页面入口  http://127.0.0.1:5173   （请用 127.0.0.1，不要用 localhost）'
Write-Host '  API 文档  http://127.0.0.1:8000/api/docs'
Write-Host '  演示账号  admin / Admin@12345    （管理员：系统管理 / 故障演练 / 审计）'
Write-Host '            analyst / Analyst@12345（分析师：报表 / 知识库 / 巡检）'
Write-Host '            viewer / Viewer@12345  （普通成员：只读对话与检索）'
Write-Host '  首次使用请把 .env.example 复制为 .env 并填写 SECRET_KEY / POSTGRES_PASSWORD / LLM_API_KEY'
Write-Host '  已打开三个服务窗口：IW-backend / IW-worker / IW-frontend'
Write-Host '  关闭对应窗口即可停止服务。'
Write-Host '=================================================='
if (-not $NoBrowser) {
    Start-Process 'http://127.0.0.1:5173'
}
Pause-IfNeeded
exit 0
