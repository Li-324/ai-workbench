<script setup>
/**
 * 近 N 日营业收入柱状图（单序列）。
 * 遵循 dataviz 规范：单序列蓝、柱宽 ≤24px、数据端 4px 圆角/基线端直角、
 * 细实线网格、仅标注端点值、悬浮/键盘聚焦 tooltip、附带表格视图（可访问性兜底）。
 */
import { computed, ref } from 'vue'
import { fmtNumber } from '../api'

const props = defineProps({
  points: { type: Array, default: () => [] }, // [{date, revenue_wan, gross_profit_wan}]
  unit: { type: String, default: '万元' },
})

const W = 640
const H = 228
const PAD = { top: 26, right: 14, bottom: 28, left: 46 }
const plotW = W - PAD.left - PAD.right
const plotH = H - PAD.top - PAD.bottom

const hoverIdx = ref(-1)
const showTable = ref(false)

function niceCeil(v) {
  if (v <= 0) return 1
  const exp = Math.floor(Math.log10(v))
  const base = Math.pow(10, exp)
  const f = v / base
  const steps = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]
  const step = steps.find((s) => f <= s) || 10
  return step * base
}

const maxVal = computed(() => niceCeil(Math.max(...props.points.map((p) => Number(p.revenue_wan) || 0), 1) * 1.06))
const ticks = computed(() => [0, maxVal.value / 2, maxVal.value])

function tickLabel(v) {
  if (v >= 10000) return `${(v / 10000).toFixed(v % 10000 === 0 ? 0 : 1)}万`
  return Math.round(v).toLocaleString('zh-CN')
}

const slot = computed(() => plotW / Math.max(props.points.length, 1))
const barW = computed(() => Math.min(24, Math.max(10, slot.value * 0.5)))

const bars = computed(() =>
  props.points.map((p, i) => {
    const v = Number(p.revenue_wan) || 0
    const h = Math.max(1, (v / maxVal.value) * plotH)
    const x = PAD.left + i * slot.value + (slot.value - barW.value) / 2
    const y = PAD.top + plotH - h
    const r = Math.min(4, h / 2, barW.value / 2)
    const w = barW.value
    const base = PAD.top + plotH
    const d = `M ${x} ${base} L ${x} ${y + r} Q ${x} ${y} ${x + r} ${y} L ${x + w - r} ${y} Q ${x + w} ${y} ${x + w} ${y + r} L ${x + w} ${base} Z`
    return { i, x, y, w, h, d, cx: x + w / 2, base, point: p, value: v }
  })
)

const lastBar = computed(() => bars.value[bars.value.length - 1])

const xLabels = computed(() =>
  bars.value
    .filter((b) => {
      const n = bars.value.length
      if (n <= 8) return true
      return b.i % 2 === 0 || b.i === n - 1
    })
    .map((b) => ({ i: b.i, cx: b.cx, text: String(b.point.date).slice(5) }))
)

const tooltip = computed(() => (hoverIdx.value >= 0 ? bars.value[hoverIdx.value] : null))
const tooltipStyle = computed(() => {
  if (!tooltip.value) return {}
  return {
    left: `${(tooltip.value.cx / W) * 100}%`,
    top: `calc(${(tooltip.value.y / H) * 100}% - 10px)`,
  }
})

const totalSum = computed(() => props.points.reduce((s, p) => s + (Number(p.revenue_wan) || 0), 0))
const avgVal = computed(() => (props.points.length ? totalSum.value / props.points.length : 0))
</script>

<template>
  <div v-if="points.length" class="chart-wrap" @mouseleave="hoverIdx = -1">
    <svg
      v-show="!showTable"
      class="chart-svg"
      :viewBox="`0 0 ${W} ${H}`"
      role="img"
      :aria-label="`近 ${points.length} 日营业收入柱状图，单位${unit}`"
    >
      <!-- 网格线 + 刻度 -->
      <g v-for="t in ticks" :key="t">
        <line
          :x1="PAD.left"
          :x2="W - PAD.right"
          :y1="PAD.top + plotH - (t / maxVal) * plotH"
          :y2="PAD.top + plotH - (t / maxVal) * plotH"
          :stroke="t === 0 ? 'var(--chart-axis)' : 'var(--chart-grid)'"
          stroke-width="1"
        />
        <text
          class="axis-text"
          :x="PAD.left - 8"
          :y="PAD.top + plotH - (t / maxVal) * plotH + 3.5"
          text-anchor="end"
        >
          {{ tickLabel(t) }}
        </text>
      </g>

      <!-- 柱 -->
      <path
        v-for="b in bars"
        :key="b.i"
        class="bar"
        :class="{ active: hoverIdx === b.i }"
        :d="b.d"
        tabindex="0"
        role="button"
        :aria-label="`${b.point.date} 营业收入 ${fmtNumber(b.value)} ${unit}`"
        @mouseenter="hoverIdx = b.i"
        @focus="hoverIdx = b.i"
        @blur="hoverIdx = -1"
      />

      <!-- 端点直接标注（仅最新一天） -->
      <text
        v-if="lastBar"
        class="value-text"
        :x="Math.min(Math.max(lastBar.cx, PAD.left + 22), W - PAD.right - 22)"
        :y="lastBar.y - 7"
        text-anchor="middle"
      >
        {{ fmtNumber(lastBar.value) }}
      </text>

      <!-- X 轴日期 -->
      <text
        v-for="l in xLabels"
        :key="l.i"
        class="axis-text"
        :x="l.cx"
        :y="H - 8"
        text-anchor="middle"
      >
        {{ l.text }}
      </text>
    </svg>

    <div v-if="tooltip && !showTable" class="chart-tooltip" :style="tooltipStyle">
      <div class="tt-date">{{ tooltip.point.date }}</div>
      <div class="tt-val">营业收入 {{ fmtNumber(tooltip.value) }} {{ unit }}</div>
      <div v-if="tooltip.point.gross_profit_wan !== undefined" class="tt-date">
        毛利 {{ fmtNumber(tooltip.point.gross_profit_wan) }} {{ unit }}
      </div>
    </div>

    <div v-if="showTable" class="table-wrap">
      <table class="table">
        <thead>
          <tr>
            <th>日期</th>
            <th class="num">营业收入（{{ unit }}）</th>
            <th class="num">毛利（{{ unit }}）</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="p in points" :key="p.date">
            <td>{{ p.date }}</td>
            <td class="num">{{ fmtNumber(p.revenue_wan) }}</td>
            <td class="num">{{ fmtNumber(p.gross_profit_wan) }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="chart-foot">
      <span class="small muted">
        近 {{ points.length }} 日合计 {{ fmtNumber(totalSum, 0) }} {{ unit }} · 日均 {{ fmtNumber(avgVal, 0) }} {{ unit }}
      </span>
      <button class="link-btn" type="button" @click="showTable = !showTable">
        {{ showTable ? '查看图表' : '表格视图' }}
      </button>
    </div>
  </div>
  <div v-else class="empty">
    <strong>暂无趋势数据</strong>
    <span>等待数据管道写入后自动展示</span>
  </div>
</template>
