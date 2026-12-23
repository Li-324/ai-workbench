<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, auth, fmtDateTime, fmtTime } from '../api'
import { hasRole } from '../roles'
import { toast } from '../toast'
import TrendChart from '../components/TrendChart.vue'

const status = ref(null)
const ready = ref(null)
const health = ref(null)
const loading = ref(true)
const checking = ref(false)
const fetchingData = ref(false)
const checkResult = ref(null)
const lastUpdated = ref(null)
let timer = null

const canOperate = computed(() => hasRole(auth.user, 'analyst'))

const FAULT_LABEL = {
  none: '无故障',
  missing_data: '数据缺失',
  row_drop: '数据不完整',
  bad_values: '脏数据',
}
const LEVEL_LABEL = { critical: '严重', warning: '告警', info: '通知' }
const LEVEL_BADGE = { critical: 'badge-red', warning: 'badge-amber', info: 'badge-neutral' }

async function fetchNoAuth(path) {
  try {
    const resp = await fetch(path)
    let data = null
    try {
      data = await resp.json()
    } catch {
      /* ignore */
    }
    return { ok: resp.ok, status: resp.status, data }
  } catch {
    return { ok: false, status: 0, data: null }
  }
}

async function refreshAll(silent = false) {
  try {
    const [st, rd, hl] = await Promise.all([
      api('/api/monitor/status'),
      fetchNoAuth('/ready'),
      fetchNoAuth('/health'),
    ])
    status.value = st
    ready.value = rd
    health.value = hl
    lastUpdated.value = new Date().toISOString()
  } catch (e) {
    if (!silent) toast.error(e.message || '加载监控状态失败')
  } finally {
    loading.value = false
  }
}

async function runCheck() {
  if (checking.value) return
  checking.value = true
  try {
    const res = await api('/api/monitor/check', { method: 'POST' })
    checkResult.value = res
    const notified = (res.alerts || []).filter((a) => a.notified).length
    const suppressed = (res.alerts || []).length - notified
    if (res.passed) {
      toast.success(res.resolved.length ? `巡检通过，已恢复 ${res.resolved.length} 条告警` : '巡检通过：数据质量正常')
    } else {
      const extra = []
      if (notified) extra.push(`推送 ${notified} 条告警`)
      if (suppressed) extra.push(`${suppressed} 条在冷却期内未重复推送`)
      toast.warning(`巡检发现 ${res.issues.length} 项问题${extra.length ? '：' + extra.join('，') : ''}`)
    }
    await refreshAll(true)
  } catch (e) {
    toast.error(e.message || '巡检执行失败')
  } finally {
    checking.value = false
  }
}

async function runFetch() {
  if (fetchingData.value) return
  fetchingData.value = true
  try {
    const res = await api('/api/monitor/fetch', { method: 'POST' })
    toast.success(`已拉取并清洗 ${res.rows} 条业务线数据（${res.date}）`)
    await refreshAll(true)
  } catch (e) {
    toast.error(e.message || '拉取数据失败')
  } finally {
    fetchingData.value = false
  }
}

// ---------- 派生状态 ----------
const readyState = computed(() => {
  const s = ready.value?.data?.status
  if (s === 'ready') return { cls: 'status-ok', text: '就绪' }
  if (s === 'degraded') return { cls: 'status-warn', text: '降级运行' }
  if (s === 'not_ready') return { cls: 'status-bad', text: '不可用' }
  return { cls: 'status-idle', text: '未知' }
})

const dataArrived = computed(() => Boolean(status.value?.data?.today_raw_exists && status.value?.data?.today_processed_exists))

const openAlerts = computed(() => status.value?.alerts_open || [])
const resolvedAlerts = computed(() => (status.value?.alerts_recent || []).filter((a) => a.status !== 'open').slice(0, 4))

const hb = computed(() => status.value?.heartbeat || {})
const quality = computed(() => status.value?.quality || null)
const latestReport = computed(() => status.value?.latest_report || null)

function jobLabel(name) {
  return { daily_report: '每日报表', data_quality: '数据质量巡检' }[name] || name
}
function runStatusBadge(s) {
  return (
    {
      success: { cls: 'badge-green', text: '成功' },
      failed: { cls: 'badge-red', text: '失败' },
      running: { cls: 'badge-amber', text: '运行中' },
      skipped: { cls: 'badge-neutral', text: '跳过' },
    }[s] || { cls: 'badge-neutral', text: s }
  )
}
function runSummary(run) {
  const d = run.detail || {}
  if (d.error) return d.error
  if (run.job_name === 'daily_report') {
    if (!d.report_id) return '无详情'
    const push = d.push ? (d.push.skipped ? `推送跳过（${d.push.summary || '已推送过'}）` : `推送 ${d.push.status}`) : '未推送'
    const st = d.report_status === 'success' ? 'AI 解读' : '模板回退'
    const g = d.grounding || {}
    return `报表 #${d.report_id} · ${st} · 校验 ${g.supported ?? '-'}/${g.total ?? '-'} · ${push}`
  }
  if (run.job_name === 'data_quality') {
    const parts = [d.passed ? '数据质量通过' : `发现 ${(d.issues || []).length} 项问题`]
    if (d.alerted?.length) parts.push(`推送 ${d.alerted.length} 条告警`)
    if (d.suppressed?.length) parts.push(`冷却期抑制 ${d.suppressed.length} 条`)
    if (d.resolved?.length) parts.push(`恢复 ${d.resolved.length} 条`)
    return parts.join(' · ')
  }
  return '—'
}

function refreshText(iso) {
  if (!iso) return '—'
  return fmtDateTime(iso)
}

onMounted(() => {
  refreshAll()
  timer = setInterval(() => {
    if (document.visibilityState === 'visible') refreshAll(true)
  }, 15000)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="stack">
    <!-- 顶部状态统计块 -->
    <div class="kpi-grid cols-3">
      <div class="kpi">
        <div class="kpi-label">服务就绪（/ready）</div>
        <div class="kpi-value is-status">
          <span class="status" :class="readyState.cls"><span class="s-dot"></span>{{ readyState.text }}</span>
        </div>
        <div class="kpi-sub">
          API {{ health?.data?.status === 'ok' ? '正常' : '异常' }} · 数据库 {{ ready?.data?.checks?.database?.ok ? '正常' : '异常' }} · 数据目录 {{ ready?.data?.checks?.data_dir?.ok ? '可写' : '不可写' }}
        </div>
      </div>

      <div class="kpi">
        <div class="kpi-label">今日数据（{{ status?.data?.today || '-' }}）</div>
        <div class="kpi-value is-status">
          <span v-if="dataArrived" class="status status-ok"><span class="s-dot"></span>已到达</span>
          <span v-else class="status status-bad"><span class="s-dot"></span>未到达</span>
        </div>
        <div class="kpi-sub">
          期望日期 {{ status?.data?.expected_date || '-' }} · 截止 {{ status?.schedule?.data_deadline || '-' }} · 故障注入：{{ FAULT_LABEL[status?.data?.demo_fault] || status?.data?.demo_fault || '-' }}
        </div>
      </div>

      <div class="kpi">
        <div class="kpi-label">开放告警</div>
        <div class="kpi-value">
          {{ openAlerts.length }}<span class="unit">条</span>
          <span v-if="openAlerts.length" class="status status-bad" style="font-size: 13px; margin-left: 6px; vertical-align: 3px"><span class="s-dot"></span>需要处理</span>
          <span v-else class="status status-ok" style="font-size: 13px; margin-left: 6px; vertical-align: 3px"><span class="s-dot"></span>运行正常</span>
        </div>
        <div class="kpi-sub">
          严重 {{ openAlerts.filter((a) => a.level === 'critical').length }} · 告警 {{ openAlerts.filter((a) => a.level === 'warning').length }} · 冷却期 {{ status?.schedule?.alert_cooldown_minutes ?? '-' }} 分钟
        </div>
      </div>

      <div class="kpi">
        <div class="kpi-label">Worker 心跳</div>
        <div class="kpi-value is-status">
          <span v-if="hb.healthy" class="status status-ok"><span class="s-dot"></span>正常 · {{ hb.age_seconds }}s 前</span>
          <span v-else-if="hb.required" class="status status-bad"><span class="s-dot"></span>离线</span>
          <span v-else class="status status-warn"><span class="s-dot"></span>未运行</span>
        </div>
        <div class="kpi-sub">
          {{ hb.healthy ? '独立调度进程运行中，每 20s 写入一次心跳' : (hb.required ? 'worker 心跳超时，请检查 worker 容器' : '本地 API 模式未启动 worker（Compose 部署会自动运行）') }}
        </div>
      </div>

      <div class="kpi">
        <div class="kpi-label">最近一次数据质量巡检</div>
        <div class="kpi-value is-status">
          <template v-if="quality">
            <span v-if="quality.passed" class="status status-ok"><span class="s-dot"></span>通过</span>
            <span v-else class="status status-bad"><span class="s-dot"></span>发现 {{ quality.issues.length }} 项问题</span>
          </template>
          <span v-else class="status status-idle"><span class="s-dot"></span>尚未巡检</span>
        </div>
        <div class="kpi-sub">
          <template v-if="quality">数据日期 {{ quality.date }} · {{ quality.trigger === 'manual' ? '手动' : '定时' }}巡检于 {{ fmtTime(quality.checked_at) }}（{{ fmtDateTime(quality.checked_at).slice(0, 10) }}）</template>
          <template v-else>启动 worker 或点击「立即巡检」后展示</template>
        </div>
      </div>

      <div class="kpi">
        <div class="kpi-label">最新经营简报</div>
        <div class="kpi-value is-status">
          <template v-if="latestReport">
            <span v-if="latestReport.status === 'success'" class="status status-ok"><span class="s-dot"></span>AI 解读</span>
            <span v-else class="status status-warn"><span class="s-dot"></span>模板回退</span>
          </template>
          <span v-else class="status status-idle"><span class="s-dot"></span>暂无报表</span>
        </div>
        <div class="kpi-sub">
          <template v-if="latestReport">
            {{ latestReport.report_date }} · 校验 {{ latestReport.grounding?.supported }}/{{ latestReport.grounding?.total }} · {{ latestReport.push_status === 'sent' ? '已推送' : (latestReport.pushed_at ? '推送' + latestReport.push_status : '未推送') }}
          </template>
          <template v-else>在「报表中心」生成第一期日报</template>
        </div>
      </div>
    </div>

    <div v-if="loading" class="card card-pad empty"><span class="spinner spinner-lg"></span></div>

    <div v-else class="grid grid-main-side">
      <!-- 左列 -->
      <div class="stack">
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">近 14 日营业收入趋势</div>
              <div class="card-desc">单位：万元 · 数据来自已清洗的每日经营数据，悬停或聚焦柱体查看明细</div>
            </div>
          </div>
          <div class="card-body">
            <TrendChart :points="status?.revenue_trend || []" unit="万元" />
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">开放告警</div>
              <div class="card-desc">同一告警在冷却期内只推送一次，后续触发仅累计次数；数据恢复后自动发送恢复通知</div>
            </div>
            <div class="card-actions">
              <span class="badge" :class="openAlerts.length ? 'badge-red' : 'badge-green'"><span class="dot"></span>{{ openAlerts.length }} 条开放</span>
            </div>
          </div>
          <div class="card-body">
            <div v-if="!openAlerts.length" class="empty" style="padding: 18px 10px">
              <div class="empty-mark" style="background: var(--good-soft); color: var(--good-text)">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" /><polyline points="22 4 12 14.01 9 11.01" /></svg>
              </div>
              <strong>当前没有开放告警</strong>
              <span>数据链路与推送通道运行正常</span>
            </div>
            <div v-else class="alert-list">
              <div v-for="a in openAlerts" :key="a.id" class="alert-item" :class="`open-${a.level}`">
                <div class="ai-head">
                  <span class="badge" :class="LEVEL_BADGE[a.level]"><span class="dot"></span>{{ LEVEL_LABEL[a.level] || a.level }}</span>
                  <span class="ai-title">{{ a.title }}</span>
                  <span class="badge badge-neutral">触发 {{ a.count }} 次</span>
                </div>
                <div class="ai-detail">{{ a.detail }}</div>
                <div class="ai-meta">
                  <span>首次发现 {{ fmtDateTime(a.first_seen_at, true) }}</span>
                  <span>最近触发 {{ fmtDateTime(a.last_seen_at, true) }}</span>
                  <span>最近推送 {{ a.last_notified_at ? fmtDateTime(a.last_notified_at, true) : '尚未推送' }}</span>
                </div>
              </div>
            </div>

            <template v-if="resolvedAlerts.length">
              <div class="row" style="margin: 16px 0 8px">
                <span class="small strong muted">最近已恢复告警</span>
              </div>
              <div class="alert-list">
                <div v-for="a in resolvedAlerts" :key="a.id" class="alert-item">
                  <div class="ai-head">
                    <span class="badge badge-green"><span class="dot"></span>已恢复</span>
                    <span class="ai-title">{{ a.title }}</span>
                    <span class="badge badge-neutral">影响期间触发 {{ a.count }} 次</span>
                  </div>
                  <div class="ai-meta">
                    <span>首次 {{ fmtDateTime(a.first_seen_at, true) }}</span>
                    <span>恢复 {{ fmtDateTime(a.resolved_at, true) }}</span>
                  </div>
                </div>
              </div>
            </template>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">最近任务执行</div>
              <div class="card-desc">定时任务与手动触发共用同一执行器，结果持久化用于审计与排障</div>
            </div>
          </div>
          <div class="card-body">
            <div v-if="!(status?.task_runs || []).length" class="empty small">暂无任务执行记录</div>
            <div v-else class="table-wrap">
              <table class="table">
                <thead>
                  <tr>
                    <th>任务</th>
                    <th>触发</th>
                    <th>状态</th>
                    <th class="num">耗时</th>
                    <th>开始时间</th>
                    <th>摘要</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="run in status.task_runs" :key="run.id">
                    <td class="nowrap strong">{{ jobLabel(run.job_name) }}</td>
                    <td class="nowrap">{{ run.trigger === 'schedule' ? '定时' : '手动' }}</td>
                    <td class="nowrap"><span class="badge" :class="runStatusBadge(run.status).cls"><span class="dot"></span>{{ runStatusBadge(run.status).text }}</span></td>
                    <td class="num">{{ run.duration_ms }} ms</td>
                    <td class="nowrap">{{ fmtDateTime(run.started_at, true) }}</td>
                    <td>{{ runSummary(run) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>

      <!-- 右列 -->
      <div class="stack">
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">运维操作</div>
              <div class="card-desc">排查故障与演练告警闭环的快捷入口</div>
            </div>
          </div>
          <div class="card-body">
            <div v-if="canOperate" class="row row-wrap" style="gap: 8px">
              <button class="btn btn-primary" :disabled="checking" @click="runCheck">
                <span v-if="checking" class="spinner"></span>
                {{ checking ? '巡检中…' : '立即巡检' }}
              </button>
              <button class="btn btn-outline" :disabled="fetchingData" @click="runFetch">
                <span v-if="fetchingData" class="spinner"></span>
                拉取今日数据
              </button>
              <button class="btn btn-ghost" @click="refreshAll()">刷新状态</button>
            </div>
            <div v-else class="small muted">当前角色（普通成员）为只读访问；立即巡检、拉取数据需要数据分析师及以上角色。</div>

            <div v-if="checkResult" class="test-result">
              <div class="row between" style="margin-bottom: 4px">
                <span class="strong">最近一次手动巡检结果</span>
                <span class="badge" :class="checkResult.passed ? 'badge-green' : 'badge-red'"><span class="dot"></span>{{ checkResult.passed ? '通过' : `${checkResult.issues.length} 项问题` }}</span>
              </div>
              <div>数据日期 {{ checkResult.date }} · 检查业务线 {{ checkResult.stats.rows }}/{{ checkResult.stats.expected_rows }} · 空值 {{ checkResult.stats.null_cells }} · 非法值 {{ checkResult.stats.invalid_values }} · 异常波动 {{ checkResult.stats.anomalies }}</div>
              <div v-for="i in checkResult.issues" :key="i.key" style="margin-top: 4px">• <b>{{ i.title }}</b>：{{ i.detail }}</div>
              <div v-if="checkResult.alerts?.length" style="margin-top: 4px">
                告警处理：{{ checkResult.alerts.map((a) => `${a.key}（${a.notified ? '已推送' : '冷却期抑制'}，累计 ${a.count} 次）`).join('；') }}
              </div>
              <div v-if="checkResult.resolved?.length" style="margin-top: 4px">已恢复告警：{{ checkResult.resolved.join('、') }}</div>
            </div>

            <div class="hint" style="margin-top: 10px">
              最近刷新：{{ lastUpdated ? fmtDateTime(lastUpdated, true) : '—' }} · 每 15 秒自动刷新
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">最近一次数据质量巡检</div>
              <div class="card-desc">规则：数据到达 / 业务线完整性 / 空值 / 非法值 / 营收异常波动（对比近 30 日中位数）</div>
            </div>
          </div>
          <div class="card-body">
            <div v-if="!quality" class="empty small">尚未执行巡检</div>
            <template v-else>
              <div class="row row-wrap" style="gap: 8px; margin-bottom: 10px">
                <span class="badge" :class="quality.passed ? 'badge-green' : 'badge-red'"><span class="dot"></span>{{ quality.passed ? '全部通过' : `${quality.issues.length} 项问题` }}</span>
                <span class="badge badge-neutral">数据日期 {{ quality.date }}</span>
                <span class="badge badge-neutral">{{ quality.trigger === 'manual' ? '手动触发' : '定时触发' }}</span>
              </div>
              <div class="kv-list" style="margin-bottom: 8px">
                <dt>业务线记录</dt>
                <dd>{{ quality.stats.rows }} / {{ quality.stats.expected_rows }}</dd>
                <dt>空值字段</dt>
                <dd>{{ quality.stats.null_cells }}</dd>
                <dt>非法值</dt>
                <dd>{{ quality.stats.invalid_values }}</dd>
                <dt>异常波动</dt>
                <dd>{{ quality.stats.anomalies }}</dd>
                <dt>巡检时间</dt>
                <dd>{{ fmtDateTime(quality.checked_at, true) }}</dd>
              </div>
              <div v-if="quality.issues.length">
                <div v-for="i in quality.issues" :key="i.key" class="issue-item">
                  <span class="badge" :class="LEVEL_BADGE[i.level]"><span class="dot"></span>{{ LEVEL_LABEL[i.level] || i.level }}</span>
                  <div class="ii-body">
                    <div class="ii-title">{{ i.title }}</div>
                    <div class="ii-detail">{{ i.detail }}</div>
                  </div>
                </div>
              </div>
              <div v-else class="small muted">所有规则均通过：数据完整、无空值、无非法值、无异常波动。</div>
            </template>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div class="card-title">调度与通知配置</div>
          </div>
          <div class="card-body">
            <dl class="kv-list">
              <dt>时区</dt>
              <dd>{{ status?.timezone }}</dd>
              <dt>定时报表</dt>
              <dd>每日 {{ status?.schedule?.report_cron }}（拉取 → 清洗 → 生成 → 推送）</dd>
              <dt>数据截止</dt>
              <dd>每日 {{ status?.schedule?.data_deadline }}（之后巡检期望当日数据）</dd>
              <dt>巡检间隔</dt>
              <dd>每 {{ status?.schedule?.quality_interval_minutes }} 分钟</dd>
              <dt>告警冷却</dt>
              <dd>{{ status?.schedule?.alert_cooldown_minutes }} 分钟（同 key 不重复推送）</dd>
              <dt>通知渠道</dt>
              <dd>
                <span v-for="ch in status?.channels?.enabled || []" :key="ch" class="badge" :class="status?.channels?.configured?.[ch] ? 'badge-green' : 'badge-amber'" style="margin-right: 5px">
                  <span class="dot"></span>{{ ch }}{{ status?.channels?.configured?.[ch] ? '' : '（未配置）' }}
                </span>
              </dd>
              <dt>飞书 Webhook</dt>
              <dd class="mono">{{ status?.channels?.feishu_webhook_masked || '未配置' }}</dd>
              <dt>演示故障</dt>
              <dd><span class="badge" :class="status?.data?.demo_fault === 'none' ? 'badge-neutral' : 'badge-amber'">{{ FAULT_LABEL[status?.data?.demo_fault] || status?.data?.demo_fault }}</span> <span class="muted tiny">（管理员可在「系统管理」中注入 / 解除）</span></dd>
            </dl>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
