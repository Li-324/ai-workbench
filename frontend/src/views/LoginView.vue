<script setup>
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, setAuth } from '../api'
import { toast } from '../toast'

const route = useRoute()
const router = useRouter()

const username = ref('')
const password = ref('')
const loading = ref(false)
const error = ref('')

const demoAccounts = [
  { role: '管理员', username: 'admin', password: 'Admin@12345', desc: '用户 / 审计 / 故障演练' },
  { role: '分析师', username: 'analyst', password: 'Analyst@12345', desc: '报表 / 知识库 / 巡检' },
  { role: '普通成员', username: 'viewer', password: 'Viewer@12345', desc: '对话 / 检索 / 查看' },
]

function fill(acc) {
  username.value = acc.username
  password.value = acc.password
  error.value = ''
}

async function submit() {
  if (!username.value.trim() || !password.value) {
    error.value = '请输入用户名和密码'
    return
  }
  loading.value = true
  error.value = ''
  try {
    const data = await api('/api/auth/login', {
      method: 'POST',
      body: { username: username.value.trim(), password: password.value },
      needAuth: false,
      retry: false,
    })
    setAuth(data)
    toast.success(`欢迎回来，${data.user.display_name || data.user.username}`)
    const redirect = typeof route.query.redirect === 'string' && route.query.redirect.startsWith('/') ? route.query.redirect : '/chat'
    router.push(redirect)
  } catch (e) {
    error.value = e?.message || '登录失败，请稍后重试'
  } finally {
    loading.value = false
  }
}

const features = [
  {
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
    title: '多模型对话',
    sub: 'DeepSeek 等多模型自由切换，SSE 流式输出',
  },
  {
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg>',
    title: 'RAG 知识库',
    sub: '文档上传解析、向量检索、引用溯源与角色密级控制',
  },
  {
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>',
    title: '自动化经营日报',
    sub: '定时取数清洗 → 指标预计算 → 大模型解读 → 飞书/企微推送',
  },
  {
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>',
    title: '监控与告警闭环',
    sub: '数据质量巡检、告警冷却去重、恢复通知与 /health 探针',
  },
]
</script>

<template>
  <div class="login-page">
    <div class="login-card">
      <section class="login-hero">
        <div>
          <div class="brand">
            <div class="brand-mark">IW</div>
            <div>
              <div class="brand-name">Insight Workbench</div>
              <div class="brand-sub" style="color: #8394ac">企业级 AI 工作台</div>
            </div>
          </div>
          <h1>让数据、知识与大模型<br />在一个工作台里闭环</h1>
          <p class="lead">面向业务团队的 AI 生产力入口：对话、知识库、自动化报表与监控告警，全部内网可部署。</p>
          <div class="login-features">
            <div v-for="f in features" :key="f.title" class="login-feature">
              <span class="lf-icon" v-html="f.icon"></span>
              <div>
                <div>{{ f.title }}</div>
                <div class="lf-sub">{{ f.sub }}</div>
              </div>
            </div>
          </div>
        </div>
        <div class="login-hero-foot">FastAPI · Vue 3 · PostgreSQL/pgvector · APScheduler · Docker Compose</div>
      </section>

      <form class="login-form" @submit.prevent="submit">
        <div>
          <h2>登录工作台</h2>
          <p class="sub" style="margin-top: 6px">使用企业账号登录，权限按角色分级（viewer / analyst / admin）</p>
        </div>

        <div v-if="error" class="login-error" role="alert">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="10" />
            <line x1="12" y1="8" x2="12" y2="12" />
            <line x1="12" y1="16" x2="12.01" y2="16" />
          </svg>
          <span>{{ error }}</span>
        </div>

        <div class="field">
          <label class="label" for="login-username">用户名</label>
          <input id="login-username" v-model="username" class="input" type="text" autocomplete="username" placeholder="请输入用户名" />
        </div>
        <div class="field">
          <label class="label" for="login-password">密码</label>
          <input id="login-password" v-model="password" class="input" type="password" autocomplete="current-password" placeholder="请输入密码" />
        </div>
        <button class="btn btn-primary btn-lg btn-block" type="submit" :disabled="loading" style="margin-top: 4px">
          <span v-if="loading" class="spinner"></span>
          {{ loading ? '登录中…' : '登 录' }}
        </button>

        <div class="demo-accounts">
          <div class="small muted">演示账号（点击自动填充，生产部署请在 .env 中修改）</div>
          <div class="row">
            <button v-for="acc in demoAccounts" :key="acc.username" type="button" class="demo-chip" :title="acc.desc" @click="fill(acc)">
              <span class="role-dot"></span>
              <span>{{ acc.role }}</span>
              <span class="muted">@{{ acc.username }}</span>
            </button>
          </div>
        </div>
      </form>
    </div>
  </div>
</template>
