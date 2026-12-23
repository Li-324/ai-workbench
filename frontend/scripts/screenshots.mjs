/**
 * 用 Playwright 驱动真实页面（Vite dev server + 本地后端），生成 README / 文档截图。
 *
 * 前置：
 *   1) 后端已启动：PYTHONPATH=backend python -m uvicorn app.main:app --port 8000
 *   2) 前端 dev server：cd frontend && npm run dev
 *   3) 首次运行会真实调用一次大模型（RAG 问答），约 2~5 秒
 * 用法：cd frontend && node scripts/screenshots.mjs [baseUrl]
 */
import { chromium } from 'playwright'
import path from 'node:path'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const OUT_DIR = path.resolve(__dirname, '../../docs/images')
const BASE = (process.argv[2] || 'http://127.0.0.1:5173').replace(/\/$/, '')
const VIEWPORT = { width: 1440, height: 900 }

fs.mkdirSync(OUT_DIR, { recursive: true })

function attachLogs(page, tag) {
  page.on('pageerror', (err) => console.log(`[${tag}][pageerror]`, err.message))
  page.on('console', (msg) => {
    if (msg.type() === 'error') console.log(`[${tag}][console.error]`, msg.text())
  })
}

async function shot(page, name) {
  await page.screenshot({ path: path.join(OUT_DIR, name), fullPage: false })
  console.log('saved', name)
}

async function loginViaUi(page, username, password) {
  await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' })
  await page.fill('#login-username', username)
  await page.fill('#login-password', password)
  await page.click('button[type=submit]')
  await page.waitForURL('**/chat**', { timeout: 20000 })
}

async function loginApi(username, password) {
  const resp = await fetch(`${BASE}/api/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  })
  if (!resp.ok) throw new Error(`api login failed: ${resp.status}`)
  return (await resp.json()).access_token
}

let browser
try {
  browser = await chromium.launch()
} catch (e) {
  console.log('未找到 Playwright Chromium，回退到系统 Edge：', e.message.split('\n')[0])
  browser = await chromium.launch({ channel: 'msedge' })
}
try {
  // ------------------------------------------------ 1. 登录页
  const ctx = await browser.newContext({ viewport: VIEWPORT, deviceScaleFactor: 1 })
  const page = await ctx.newPage()
  attachLogs(page, 'analyst')
  await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' })
  await page.waitForTimeout(400)
  await shot(page, 'login.png')

  // ------------------------------------------------ 2. 智能助手（真实 RAG 流式问答）
  await page.click('.demo-chip:has-text("分析师")')
  await page.click('button[type=submit]')
  await page.waitForURL('**/chat**', { timeout: 20000 })
  await page.waitForSelector('.chat-panel', { timeout: 20000 })
  await page.waitForTimeout(1800)
  if ((await page.locator('.suggestion').count()) === 0) {
    await page.click('button:has-text("新建对话")')
  }
  await page.waitForSelector('.suggestion', { timeout: 20000 })
  await page.click('.suggestion:has-text("出差住宿标准")')
  await page.waitForSelector('.msg-assistant .msg-meta', { timeout: 120000 })
  await page.waitForTimeout(600)
  const details = page.locator('.cite-details summary').first()
  if (await details.count()) {
    await details.click().catch(() => {})
  }
  await page.evaluate(() => {
    const el = document.querySelector('.chat-scroll')
    if (el) el.scrollTop = 0
  })
  await page.waitForTimeout(500)
  await shot(page, 'chat.png')

  // ------------------------------------------------ 3. 知识库
  await page.click('.nav-item:has-text("知识库")')
  await page.waitForSelector('.table-wrap tbody tr', { timeout: 20000 })
  await page.fill('input[placeholder^="例如：出差住宿标准"]', '出差住宿标准是多少？')
  await page.getByRole('button', { name: '检索', exact: true }).click()
  await page.waitForSelector('.result-item', { timeout: 15000 })
  await page.waitForTimeout(500)
  await shot(page, 'knowledge.png')

  // ------------------------------------------------ 4. 报表中心
  await page.click('.nav-item:has-text("报表中心")')
  await page.waitForSelector('.report-item', { timeout: 20000 })
  await page.waitForSelector('.kpi-grid', { timeout: 20000 })
  await page.waitForTimeout(1000)
  await shot(page, 'reports.png')
  await ctx.close()

  // ------------------------------------------------ 5. 管理员：故障注入 + 监控
  const adminCtx = await browser.newContext({ viewport: VIEWPORT, deviceScaleFactor: 1 })
  const ap = await adminCtx.newPage()
  attachLogs(ap, 'admin')
  await loginViaUi(ap, 'admin', 'Admin@12345')
  await ap.goto(`${BASE}/admin`, { waitUntil: 'networkidle' })
  await ap.waitForSelector('.fault-option', { timeout: 20000 })
  await ap.click('.fault-option:has-text("数据缺失")')
  await ap.click('button:has-text("应用故障设置")')
  await ap.waitForSelector('.badge:has-text("当前：数据缺失")', { timeout: 20000 })
  await ap.waitForTimeout(700)
  await shot(ap, 'admin.png')

  // 故障注入后监控面板应显示「今日数据未到达」
  await ap.goto(`${BASE}/monitor`, { waitUntil: 'networkidle' })
  await ap.waitForSelector('.kpi-grid', { timeout: 20000 })
  await ap.waitForSelector('.kpi:has-text("今日数据") .status-bad', { timeout: 20000 })
  await ap.waitForTimeout(1200)
  await shot(ap, 'monitor-fault.png')

  // 通过 API 解除故障并重新拉取今日数据（不触发巡检推送）
  const adminTok = await loginApi('admin', 'Admin@12345')
  let resp = await fetch(`${BASE}/api/admin/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${adminTok}` },
    body: JSON.stringify({ demo_fault: 'none' }),
  })
  console.log('restore settings:', resp.status)
  const analystTok = await loginApi('analyst', 'Analyst@12345')
  resp = await fetch(`${BASE}/api/monitor/fetch`, { method: 'POST', headers: { Authorization: `Bearer ${analystTok}` } })
  console.log('restore fetch:', resp.status, (await resp.text()).slice(0, 120))

  await ap.goto(`${BASE}/monitor`, { waitUntil: 'networkidle' })
  await ap.waitForSelector('.kpi-grid', { timeout: 20000 })
  await ap.waitForSelector('.kpi:has-text("今日数据") .status-ok', { timeout: 20000 })
  await ap.waitForTimeout(1500)
  await shot(ap, 'monitor.png')
  await adminCtx.close()

  console.log('ALL DONE ->', OUT_DIR)
} finally {
  await browser.close()
}
