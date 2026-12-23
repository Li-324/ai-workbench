<script setup>
import { onMounted, reactive, ref } from 'vue'
import { api, auth, fmtDateTime } from '../api'
import { ROLE_LABEL } from '../roles'
import { toast } from '../toast'

const settings = ref(null)
const users = ref([])
const audits = ref([])
const loading = ref(true)

const faultChoice = ref('none')
const savingFault = ref(false)
const testingChannel = ref('')
const testResults = reactive({})

const newUser = reactive({ username: '', display_name: '', password: '', role: 'viewer' })
const creatingUser = ref(false)

const FAULTS = [
  { value: 'none', title: '无故障', desc: '上游数据正常产出，6 条业务线完整。设为无故障后不会自动补数，需要点击「拉取今日数据」恢复。' },
  { value: 'missing_data', title: '数据缺失', desc: '模拟上游无响应：清除今日数据，巡检报「数据缺失」，生成报表返回 409。' },
  { value: 'row_drop', title: '数据不完整', desc: '仅到达 3/6 条业务线，巡检报「数据不完整」。' },
  { value: 'bad_values', title: '脏数据', desc: '注入负营收、不良率越界、成本空值、营收暴涨/骤降，一次触发多条告警。' },
]

const ACTION_LABEL = {
  login: '登录',
  login_failed: '登录失败',
  token_refresh: '刷新令牌',
  change_password: '修改密码',
  chat: '对话',
  doc_upload: '上传文档',
  doc_upload_failed: '文档解析失败',
  doc_delete: '删除文档',
  doc_reindex: '重建索引',
  report_generate: '生成报表',
  report_generate_failed: '生成报表失败',
  report_push: '推送报表',
  monitor_check: '手动巡检',
  monitor_fetch: '拉取数据',
  monitor_fetch_failed: '拉取数据失败',
  settings_update: '修改系统设置',
  notify_test: '通知测试',
  user_create: '新建用户',
  user_update: '修改用户',
}
const ACTION_BADGE = {
  login_failed: 'badge-amber',
  doc_upload_failed: 'badge-amber',
  report_generate_failed: 'badge-amber',
  monitor_fetch_failed: 'badge-amber',
  doc_delete: 'badge-red',
  settings_update: 'badge-violet',
  user_create: 'badge-blue',
  user_update: 'badge-blue',
  notify_test: 'badge-blue',
}

async function loadSettings() {
  settings.value = await api('/api/admin/settings')
  faultChoice.value = settings.value.demo_fault
}
async function loadUsers() {
  users.value = await api('/api/admin/users')
}
async function loadAudits() {
  const data = await api('/api/admin/audit-logs?limit=100')
  audits.value = data.logs || []
}
async function loadAll() {
  loading.value = true
  try {
    await Promise.all([loadSettings(), loadUsers(), loadAudits()])
  } catch (e) {
    toast.error(e.message || '加载管理数据失败')
  } finally {
    loading.value = false
  }
}

async function applyFault() {
  if (savingFault.value) return
  if (faultChoice.value === settings.value?.demo_fault && faultChoice.value === 'none') {
    toast.info('当前已是「无故障」状态')
    return
  }
  savingFault.value = true
  try {
    const res = await api('/api/admin/settings', { method: 'PUT', body: { demo_fault: faultChoice.value } })
    settings.value = res
    const applied = res.fault_applied
    if (faultChoice.value === 'none') toast.success('已解除故障注入。请到监控面板点击「拉取今日数据」→「立即巡检」完成恢复')
    else if (applied === 'missing_data_simulated') toast.warning('已注入「数据缺失」：今日数据已模拟为未到达，可到监控面板巡检验证告警')
    else toast.warning('已注入故障并立即作用于今日数据，可到监控面板巡检验证告警')
    await loadAudits()
  } catch (e) {
    toast.error(e.message || '保存失败')
  } finally {
    savingFault.value = false
  }
}

async function testChannel(ch) {
  if (testingChannel.value) return
  testingChannel.value = ch
  try {
    const res = await api('/api/admin/notify/test', { method: 'POST', body: { channel: ch } })
    testResults[ch] = res
    if (res.status === 'sent') toast.success('测试消息已发送成功')
    else if (res.ok) toast.warning(`部分渠道发送成功：${res.summary}`)
    else toast.error(`测试消息发送失败：${res.summary}`)
    await loadAudits()
  } catch (e) {
    toast.error(e.message || '发送测试消息失败')
  } finally {
    testingChannel.value = ''
  }
}

function channelConfigured(ch) {
  if (ch === 'all') return true
  return Boolean(settings.value?.channels_configured?.[ch])
}

async function createUser() {
  if (creatingUser.value) return
  if (!/^[a-zA-Z0-9_.-]{3,32}$/.test(newUser.username.trim())) {
    toast.warning('用户名需为 3–32 位字母、数字、下划线、点或短横线')
    return
  }
  if (newUser.password.length < 8) {
    toast.warning('初始密码至少 8 位，且包含字母和数字')
    return
  }
  creatingUser.value = true
  try {
    const u = await api('/api/admin/users', { method: 'POST', body: { ...newUser, username: newUser.username.trim(), display_name: newUser.display_name.trim() } })
    toast.success(`用户 ${u.username} 已创建（${ROLE_LABEL[u.role]}）`)
    newUser.username = ''
    newUser.display_name = ''
    newUser.password = ''
    newUser.role = 'viewer'
    await Promise.all([loadUsers(), loadAudits()])
  } catch (e) {
    toast.error(e.message || '创建用户失败')
  } finally {
    creatingUser.value = false
  }
}

async function changeRole(u, role) {
  try {
    const res = await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { role } })
    toast.success(`${res.username} 的角色已改为 ${ROLE_LABEL[res.role]}`)
    await Promise.all([loadUsers(), loadAudits()])
  } catch (e) {
    toast.error(e.message || '修改角色失败')
    await loadUsers()
  }
}

async function toggleActive(u) {
  try {
    const res = await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { is_active: !u.is_active } })
    toast.success(`${res.username} 已${res.is_active ? '启用' : '停用'}`)
    await Promise.all([loadUsers(), loadAudits()])
  } catch (e) {
    toast.error(e.message || '操作失败')
  }
}

async function resetPassword(u) {
  const pw = window.prompt(`为 ${u.username} 设置新密码（至少 8 位，需同时包含字母和数字）：`)
  if (!pw) return
  try {
    await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { password: pw } })
    toast.success(`${u.username} 的密码已重置，其所有登录会话已失效`)
    await loadAudits()
  } catch (e) {
    toast.error(e.message || '重置密码失败')
  }
}

function shortDetail(detail) {
  if (!detail) return '-'
  const s = JSON.stringify(detail)
  return s.length > 140 ? s.slice(0, 140) + '…' : s
}

function channelLabel(ch) {
  return { all: '全部渠道', feishu: '飞书', wecom: '企业微信', console: '控制台' }[ch] || ch
}

onMounted(loadAll)
</script>

<template>
  <div class="stack">
    <div v-if="loading" class="card card-pad empty"><span class="spinner spinner-lg"></span></div>

    <template v-else>
      <!-- 故障演练 -->
      <div class="card">
        <div class="card-head">
          <div>
            <div class="card-title">演示故障注入（监控告警演练）</div>
            <div class="card-desc">选择故障并应用后立即作用于「今天」的模拟上游数据；解除后需在监控面板点击「拉取今日数据」补数，再巡检即可触发恢复通知</div>
          </div>
          <div class="card-actions">
            <span class="badge" :class="settings?.demo_fault === 'none' ? 'badge-neutral' : 'badge-amber'">
              <span class="dot"></span>当前：{{ FAULTS.find((f) => f.value === settings?.demo_fault)?.title || settings?.demo_fault }}
            </span>
          </div>
        </div>
        <div class="card-body">
          <div class="fault-grid" role="radiogroup" aria-label="故障注入选项">
            <button
              v-for="f in FAULTS"
              :key="f.value"
              type="button"
              class="fault-option"
              :class="{ selected: faultChoice === f.value }"
              role="radio"
              :aria-checked="faultChoice === f.value"
              @click="faultChoice = f.value"
            >
              <div class="fo-title">
                <span class="badge" :class="f.value === 'none' ? 'badge-green' : 'badge-amber'" style="height: 18px; padding: 0 6px; font-size: 11px">{{ f.value === 'none' ? '正常' : '故障' }}</span>
                {{ f.title }}
              </div>
              <div class="fo-desc">{{ f.desc }}</div>
            </button>
          </div>
          <div class="row between row-wrap" style="margin-top: 14px">
            <span class="hint">提示：应用「数据缺失」后，可将监控面板 → 立即巡检的告警与飞书群消息对照验证（冷却期内不会重复推送）。</span>
            <button class="btn btn-primary" :disabled="savingFault" @click="applyFault">
              <span v-if="savingFault" class="spinner"></span>
              {{ savingFault ? '应用中…' : '应用故障设置' }}
            </button>
          </div>
        </div>
      </div>

      <!-- 通知渠道 -->
      <div class="card">
        <div class="card-head">
          <div>
            <div class="card-title">通知渠道</div>
            <div class="card-desc">定时报表、告警与恢复通知会推送到所有已启用且已配置的渠道</div>
          </div>
        </div>
        <div class="card-body">
          <div class="grid grid-3" style="margin-bottom: 14px">
            <div class="kpi" style="box-shadow: none; background: var(--surface-2)">
              <div class="kpi-label">飞书群机器人</div>
              <div class="kpi-value is-status">
                <span v-if="settings?.channels_configured?.feishu" class="status status-ok"><span class="s-dot"></span>已配置</span>
                <span v-else class="status status-idle"><span class="s-dot"></span>未配置</span>
              </div>
              <div class="kpi-sub mono">{{ settings?.feishu_webhook_masked || '未配置 FEISHU_WEBHOOK_URL' }}</div>
              <div class="kpi-sub">签名校验：{{ settings?.feishu_sign_enabled ? '已开启' : '未开启' }} · 启用：{{ settings?.channels?.includes('feishu') ? '是' : '否' }}</div>
            </div>
            <div class="kpi" style="box-shadow: none; background: var(--surface-2)">
              <div class="kpi-label">企业微信群机器人</div>
              <div class="kpi-value is-status">
                <span v-if="settings?.channels_configured?.wecom" class="status status-ok"><span class="s-dot"></span>已配置</span>
                <span v-else class="status status-idle"><span class="s-dot"></span>未配置</span>
              </div>
              <div class="kpi-sub">Markdown 内容自动按 4096 字节上限截断</div>
              <div class="kpi-sub">启用：{{ settings?.channels?.includes('wecom') ? '是' : '否' }}</div>
            </div>
            <div class="kpi" style="box-shadow: none; background: var(--surface-2)">
              <div class="kpi-label">大模型与向量</div>
              <div class="kpi-value is-status">
                <span class="status" :class="settings?.llm?.key_configured ? 'status-ok' : 'status-bad'"><span class="s-dot"></span>{{ settings?.llm?.key_configured ? 'LLM 已配置' : 'LLM 未配置' }}</span>
              </div>
              <div class="kpi-sub">{{ settings?.llm?.default_model }} · 模型：{{ (settings?.llm?.models || []).join(' / ') }}</div>
              <div class="kpi-sub">Embedding：{{ settings?.embedding?.provider }}（{{ settings?.embedding?.dim }} 维）</div>
            </div>
          </div>

          <div class="row row-wrap" style="gap: 8px">
            <button
              v-for="ch in ['all', 'feishu', 'wecom', 'console']"
              :key="ch"
              class="btn btn-outline"
              :disabled="!channelConfigured(ch) || Boolean(testingChannel)"
              :title="channelConfigured(ch) ? '' : '未配置，无法发送'"
              @click="testChannel(ch)"
            >
              <span v-if="testingChannel === ch" class="spinner"></span>
              发送测试消息（{{ channelLabel(ch) }}）
            </button>
          </div>

          <template v-for="(res, ch) in testResults" :key="ch">
            <div class="test-result">
              <div class="row row-wrap" style="gap: 8px; margin-bottom: 4px">
                <span class="strong">{{ channelLabel(ch) }}</span>
                <span class="badge" :class="res.status === 'sent' ? 'badge-green' : (res.ok ? 'badge-amber' : 'badge-red')"><span class="dot"></span>{{ res.status === 'sent' ? '全部成功' : (res.ok ? '部分成功' : '发送失败') }}</span>
              </div>
              <div v-for="r in res.results" :key="r.channel" class="small">
                {{ channelLabel(r.channel) }}：{{ r.ok ? '发送成功' : r.detail }}
              </div>
            </div>
          </template>
        </div>
      </div>

      <!-- 用户管理 -->
      <div class="card">
        <div class="card-head">
          <div>
            <div class="card-title">用户管理</div>
            <div class="card-desc">角色权限：admin（全部）＞ analyst（报表 / 知识库 / 巡检）＞ viewer（对话 / 检索 / 查看）</div>
          </div>
        </div>
        <div class="card-body stack" style="gap: 14px">
          <div class="form-inline">
            <div class="field">
              <label class="label" for="nu-username">用户名</label>
              <input id="nu-username" v-model="newUser.username" class="input" placeholder="如 zhangsan" maxlength="32" />
            </div>
            <div class="field">
              <label class="label" for="nu-display">显示名</label>
              <input id="nu-display" v-model="newUser.display_name" class="input" placeholder="如 张三" maxlength="64" />
            </div>
            <div class="field">
              <label class="label" for="nu-password">初始密码</label>
              <input id="nu-password" v-model="newUser.password" class="input" type="password" placeholder="≥8 位，含字母和数字" autocomplete="new-password" />
            </div>
            <div class="field" style="flex: 0 0 150px">
              <label class="label" for="nu-role">角色</label>
              <select id="nu-role" v-model="newUser.role" class="select">
                <option value="viewer">普通成员</option>
                <option value="analyst">数据分析师</option>
                <option value="admin">系统管理员</option>
              </select>
            </div>
            <button class="btn btn-primary" :disabled="creatingUser" @click="createUser">
              <span v-if="creatingUser" class="spinner"></span>
              创建用户
            </button>
          </div>

          <div class="table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <th>用户</th>
                  <th>角色</th>
                  <th>状态</th>
                  <th>创建时间</th>
                  <th>最近登录</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="u in users" :key="u.id">
                  <td>
                    <div class="strong">{{ u.display_name || u.username }} <span v-if="u.id === auth.user?.id" class="badge badge-blue" style="margin-left: 4px">当前账号</span></div>
                    <div class="tiny muted">@{{ u.username }} · ID {{ u.id }}</div>
                  </td>
                  <td>
                    <select
                      class="select"
                      style="height: 30px; width: 140px; font-size: 12.5px"
                      :value="u.role"
                      :disabled="u.id === auth.user?.id"
                      :title="u.id === auth.user?.id ? '不能修改自己的角色' : '修改角色'"
                      @change="changeRole(u, $event.target.value)"
                    >
                      <option value="viewer">普通成员</option>
                      <option value="analyst">数据分析师</option>
                      <option value="admin">系统管理员</option>
                    </select>
                  </td>
                  <td>
                    <span class="badge" :class="u.is_active ? 'badge-green' : 'badge-neutral'"><span class="dot"></span>{{ u.is_active ? '启用' : '停用' }}</span>
                  </td>
                  <td class="nowrap">{{ fmtDateTime(u.created_at) }}</td>
                  <td class="nowrap">{{ u.last_login_at ? fmtDateTime(u.last_login_at) : '从未登录' }}</td>
                  <td>
                    <div class="cell-actions">
                      <button class="btn btn-outline btn-sm" :disabled="u.id === auth.user?.id || !u.is_active" :title="u.id === auth.user?.id ? '不能停用自己' : ''" @click="toggleActive(u)">
                        {{ u.is_active ? '停用' : '启用' }}
                      </button>
                      <button class="btn btn-ghost btn-sm" @click="resetPassword(u)">重置密码</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- 审计日志 -->
      <div class="card">
        <div class="card-head">
          <div>
            <div class="card-title">审计日志</div>
            <div class="card-desc">最近 100 条关键操作（登录、对话、文档、报表、巡检、用户与设置变更）</div>
          </div>
          <div class="card-actions">
            <button class="btn btn-outline btn-sm" @click="loadAudits">刷新</button>
          </div>
        </div>
        <div class="card-body">
          <div class="table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>用户</th>
                  <th>动作</th>
                  <th>资源</th>
                  <th>详情</th>
                  <th>IP</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="l in audits" :key="l.id">
                  <td class="nowrap">{{ fmtDateTime(l.created_at, true) }}</td>
                  <td class="nowrap">{{ l.username || '-' }}</td>
                  <td class="nowrap"><span class="badge" :class="ACTION_BADGE[l.action] || 'badge-neutral'">{{ ACTION_LABEL[l.action] || l.action }}</span></td>
                  <td class="nowrap mono">{{ l.resource || '-' }}</td>
                  <td class="log-detail">{{ shortDetail(l.detail) }}</td>
                  <td class="nowrap mono">{{ l.ip || '-' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
