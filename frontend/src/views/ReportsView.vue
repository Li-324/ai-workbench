<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, auth, fmtDateTime, fmtNumber, fmtPct } from '../api'
import { hasRole } from '../roles'
import { toast } from '../toast'
import MarkdownView from '../components/MarkdownView.vue'

const reports = ref([])
const selectedId = ref(null)
const detail = ref(null)
const loadingList = ref(true)
const loadingDetail = ref(false)
const generating = ref(false)
const pushing = ref(false)

const canManage = computed(() => hasRole(auth.user, 'analyst'))

const headline = computed(() => detail.value?.metrics?.headline || null)
const dod = computed(() => detail.value?.metrics?.dod_pct || {})
const wow = computed(() => detail.value?.metrics?.wow_pct || {})
const trendPct = computed(() => detail.value?.metrics?.revenue_vs_30d_avg_pct)

const banner = computed(() => {
  const d = detail.value
  if (!d) return null
  const g = d.grounding_detail || {}
  if (d.status === 'fallback') {
    return {
      cls: 'warn',
      title: '已回退为确定性模板',
      text: `LLM 调用失败或输出未通过数字校验（${g.reason || '未知原因'}）。当前正文由预计算指标确定性生成，所有数字均来自指标数据。`,
    }
  }
  const unsupported = g.unsupported || []
  if ((g.unsupported_count || 0) > 0 || (g.ratio || 0) > 0) {
    return {
      cls: 'warn',
      title: `数字回填校验：${g.supported}/${g.total} 通过，${g.unsupported_count} 个数字未能核验`,
      text: `未核验数字：${unsupported.join('、')}（占比 ${((g.ratio || 0) * 100).toFixed(1)}%，低于 ${Math.round((g.threshold || 0.2) * 100)}% 拦截阈值，保留原文）。可能是模型自行推算的派生值，请人工复核。`,
    }
  }
  return {
    cls: 'ok',
    title: `数字回填校验通过：${g.supported}/${g.total}`,
    text: '正文中所有数字均可追溯到预计算指标（允许四舍五入误差 ±0.55）。',
  }
})

function statusMeta(r) {
  return r.status === 'success'
    ? { cls: 'badge-green', text: 'AI 解读' }
    : { cls: 'badge-amber', text: '模板回退' }
}

function pushMeta(r) {
  if (!r.pushed_at) return { cls: 'badge-neutral', text: '未推送' }
  if (r.push_status === 'sent') return { cls: 'badge-green', text: '已推送' }
  if (r.push_status === 'partial') return { cls: 'badge-amber', text: '部分推送' }
  return { cls: 'badge-red', text: '推送失败' }
}

function groundingText(r) {
  const g = r.grounding || {}
  if (g.supported === undefined || g.total === undefined) return '校验 -'
  return `校验 ${g.supported}/${g.total}`
}

function deltaInfo(v) {
  if (v === null || v === undefined) return { cls: 'flat', glyph: '–', text: '环比 —' }
  if (v > 0) return { cls: 'up', glyph: '▲', text: `环比 ${fmtPct(v)}` }
  if (v < 0) return { cls: 'down', glyph: '▼', text: `环比 ${fmtPct(v)}` }
  return { cls: 'flat', glyph: '–', text: '环比 0.0%' }
}

async function loadReports() {
  loadingList.value = true
  try {
    const data = await api('/api/reports?limit=30')
    reports.value = data.reports || []
  } catch (e) {
    toast.error(e.message || '加载报表列表失败')
  } finally {
    loadingList.value = false
  }
}

async function selectReport(id) {
  if (selectedId.value === id && detail.value) return
  selectedId.value = id
  loadingDetail.value = true
  try {
    detail.value = await api(`/api/reports/${id}`)
  } catch (e) {
    toast.error(e.message || '加载报表详情失败')
  } finally {
    loadingDetail.value = false
  }
}

async function generateReport() {
  if (generating.value) return
  generating.value = true
  try {
    const res = await api('/api/reports/generate', { method: 'POST', body: {} })
    if (res.status === 'success') {
      toast.success(`今日报表已生成（${res.model} · ${(res.latency_ms / 1000).toFixed(1)}s）`)
    } else {
      toast.warning('LLM 输出未通过校验，已自动回退为确定性模板')
    }
    await loadReports()
    selectedId.value = res.id
    detail.value = res
  } catch (e) {
    toast.error(e.message || '生成报表失败')
  } finally {
    generating.value = false
  }
}

async function pushReport() {
  if (!detail.value || pushing.value) return
  pushing.value = true
  try {
    const res = await api(`/api/reports/${detail.value.id}/push`, { method: 'POST' })
    const okChannels = res.push.results.filter((r) => r.ok).map((r) => r.channel)
    if (res.push.status === 'sent') {
      toast.success(`报表已推送到：${okChannels.join('、')}`)
    } else {
      toast.error(`推送未完全成功（${res.push.status}）：${res.push.summary}`)
    }
    detail.value = { ...detail.value, ...res.report }
    await loadReports()
  } catch (e) {
    toast.error(e.message || '推送失败')
  } finally {
    pushing.value = false
  }
}

async function copyMarkdown() {
  if (!detail.value) return
  try {
    await navigator.clipboard.writeText(detail.value.summary_md || '')
    toast.success('Markdown 已复制到剪贴板')
  } catch {
    toast.error('复制失败，请手动选择正文复制')
  }
}

onMounted(async () => {
  await loadReports()
  if (reports.value.length) await selectReport(reports.value[0].id)
})
</script>

<template>
  <div class="reports-layout">
    <!-- 左侧列表 -->
    <aside class="card">
      <div class="card-head">
        <div>
          <div class="card-title">历史报表</div>
          <div class="card-desc">共 {{ reports.length }} 期 · 每日自动生成</div>
        </div>
        <div class="card-actions">
          <button v-if="canManage" class="btn btn-primary btn-sm" :disabled="generating" @click="generateReport">
            <span v-if="generating" class="spinner"></span>
            {{ generating ? '生成中…' : '生成今日报表' }}
          </button>
        </div>
      </div>
      <div class="report-list">
        <div v-if="loadingList" class="empty"><span class="spinner"></span></div>
        <div v-else-if="!reports.length" class="empty small">
          <strong>还没有报表</strong>
          <span v-if="canManage">点击右上角「生成今日报表」立即生成第一期</span>
          <span v-else>等待分析师或定时任务生成日报</span>
        </div>
        <button
          v-for="r in reports"
          :key="r.id"
          class="report-item"
          :class="{ active: r.id === selectedId }"
          @click="selectReport(r.id)"
        >
          <div class="row between">
            <span class="ri-date">{{ r.report_date }}</span>
            <span class="badge" :class="statusMeta(r).cls"><span class="dot"></span>{{ statusMeta(r).text }}</span>
          </div>
          <div class="ri-meta">
            <span class="badge badge-neutral">{{ groundingText(r) }}</span>
            <span class="badge" :class="pushMeta(r).cls">{{ pushMeta(r).text }}</span>
          </div>
          <div class="tiny muted">{{ r.model || '-' }} · {{ (r.latency_ms / 1000).toFixed(1) }}s · 更新 {{ fmtDateTime(r.updated_at) }}</div>
        </button>
      </div>
    </aside>

    <!-- 右侧详情 -->
    <section class="report-detail">
      <div v-if="loadingDetail" class="card card-pad empty"><span class="spinner spinner-lg"></span></div>

      <div v-else-if="!detail" class="card">
        <div class="empty" style="padding: 60px 20px">
          <div class="empty-mark">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /><line x1="16" y1="13" x2="8" y2="13" /><line x1="16" y1="17" x2="8" y2="17" /></svg>
          </div>
          <strong>选择或生成一期报表</strong>
          <span>报表 = 预计算指标（pandas）+ 大模型解读 + 数字回填校验，可一键推送到飞书 / 企微群机器人</span>
        </div>
      </div>

      <template v-else>
        <!-- 头部 + KPI + 校验结论 -->
        <div class="card card-pad">
          <div class="report-head">
            <div>
              <h2>{{ detail.title }}</h2>
              <div class="meta-row">
                <span class="badge" :class="statusMeta(detail).cls"><span class="dot"></span>{{ statusMeta(detail).text }}</span>
                <span class="badge badge-blue">{{ detail.model || '-' }}</span>
                <span class="badge" :class="pushMeta(detail).cls">{{ pushMeta(detail).text }}</span>
                <span class="badge badge-neutral">{{ detail.trigger === 'schedule' ? '定时生成' : '手动生成' }}</span>
                <span v-if="!canManage" class="badge badge-neutral">只读角色</span>
              </div>
            </div>
            <div class="card-actions">
              <button class="btn btn-outline btn-sm" @click="copyMarkdown">复制 Markdown</button>
              <button v-if="canManage" class="btn btn-primary btn-sm" :disabled="pushing" @click="pushReport">
                <span v-if="pushing" class="spinner"></span>
                {{ pushing ? '推送中…' : '推送到群机器人' }}
              </button>
            </div>
          </div>

          <div v-if="banner" class="validation-banner" :class="banner.cls" style="margin-top: 14px" role="status">
            <svg v-if="banner.cls === 'ok'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" /><polyline points="22 4 12 14.01 9 11.01" /></svg>
            <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" /><line x1="12" y1="9" x2="12" y2="13" /><line x1="12" y1="17" x2="12.01" y2="17" /></svg>
            <div>
              <b>{{ banner.title }}</b>
              <div>{{ banner.text }}</div>
            </div>
          </div>

          <div v-if="headline" class="kpi-grid" style="margin-top: 16px">
            <div class="kpi">
              <div class="kpi-label">营业收入</div>
              <div class="kpi-value">{{ fmtNumber(headline.revenue_wan) }}<span class="unit">万元</span></div>
              <div class="kpi-delta" :class="deltaInfo(dod.revenue_wan).cls">{{ deltaInfo(dod.revenue_wan).glyph }} {{ deltaInfo(dod.revenue_wan).text }}</div>
              <div class="kpi-sub">较近30日均值 {{ fmtPct(trendPct) }} · 周同比 {{ fmtPct(wow.revenue_wan) }}</div>
            </div>
            <div class="kpi">
              <div class="kpi-label">毛利</div>
              <div class="kpi-value">{{ fmtNumber(headline.gross_profit_wan) }}<span class="unit">万元</span></div>
              <div class="kpi-delta" :class="deltaInfo(dod.gross_profit_wan).cls">{{ deltaInfo(dod.gross_profit_wan).glyph }} {{ deltaInfo(dod.gross_profit_wan).text }}</div>
              <div class="kpi-sub">毛利率 {{ fmtNumber(headline.gross_margin_pct, 1) }}%</div>
            </div>
            <div class="kpi">
              <div class="kpi-label">毛利率</div>
              <div class="kpi-value">{{ fmtNumber(headline.gross_margin_pct, 1) }}<span class="unit">%</span></div>
              <div class="kpi-sub">成本 {{ fmtNumber(headline.cost_wan) }} 万元</div>
            </div>
            <div class="kpi">
              <div class="kpi-label">新增客户</div>
              <div class="kpi-value">{{ fmtNumber(headline.new_customers, 0) }}<span class="unit">户</span></div>
              <div class="kpi-delta" :class="deltaInfo(dod.new_customers).cls">{{ deltaInfo(dod.new_customers).glyph }} {{ deltaInfo(dod.new_customers).text }}</div>
              <div class="kpi-sub">活跃用户 {{ fmtNumber(headline.active_users, 0) }} 户</div>
            </div>
            <div class="kpi">
              <div class="kpi-label">加权不良率</div>
              <div class="kpi-value">{{ fmtNumber(headline.weighted_npl_pct, 2) }}<span class="unit">%</span></div>
              <div class="kpi-sub">按各业务线营收加权 · 交易 {{ fmtNumber(headline.transactions, 0) }} 笔</div>
            </div>
          </div>
        </div>

        <!-- 正文 -->
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">简报正文</div>
              <div class="card-desc">四段式结构：核心结论 / 分业务表现 / 风险与关注 / 建议</div>
            </div>
          </div>
          <div class="card-body">
            <MarkdownView :source="detail.summary_md" />
          </div>
        </div>

        <!-- 元信息 -->
        <div class="card">
          <div class="card-head">
            <div class="card-title">生成与推送信息</div>
          </div>
          <div class="card-body">
            <div class="report-meta-grid">
              <div>
                <div class="rm-label">生成模型</div>
                <div class="rm-value">{{ detail.model || '-' }}</div>
              </div>
              <div>
                <div class="rm-label">生成耗时</div>
                <div class="rm-value">{{ (detail.latency_ms / 1000).toFixed(2) }} s</div>
              </div>
              <div>
                <div class="rm-label">Tokens（入 / 出）</div>
                <div class="rm-value">{{ detail.prompt_tokens }} / {{ detail.completion_tokens }}</div>
              </div>
              <div>
                <div class="rm-label">生成时间</div>
                <div class="rm-value">{{ fmtDateTime(detail.updated_at, true) }}</div>
              </div>
              <div>
                <div class="rm-label">最近推送时间</div>
                <div class="rm-value">{{ detail.pushed_at ? fmtDateTime(detail.pushed_at, true) : '尚未推送' }}</div>
              </div>
              <div>
                <div class="rm-label">数据质量</div>
                <div class="rm-value">
                  <span v-if="detail.metrics?.data_quality?.passed" class="status status-ok"><span class="s-dot"></span>校验通过</span>
                  <span v-else class="status status-bad"><span class="s-dot"></span>{{ (detail.metrics?.data_quality?.issues || []).join('；') || '存在异常' }}</span>
                </div>
              </div>
            </div>
            <div v-if="detail.push_error" class="validation-banner error" style="margin-top: 12px">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10" /><line x1="15" y1="9" x2="9" y2="15" /><line x1="9" y1="9" x2="15" y2="15" /></svg>
              <div><b>最近一次推送未完全成功：</b>{{ detail.push_error }}</div>
            </div>
          </div>
        </div>
      </template>
    </section>
  </div>
</template>
