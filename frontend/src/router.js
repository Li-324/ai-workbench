import { createRouter, createWebHistory } from 'vue-router'
import { auth } from './api'
import { hasRole } from './roles'

const routes = [
  {
    path: '/login',
    name: 'login',
    component: () => import('./views/LoginView.vue'),
    meta: { public: true, title: '登录' },
  },
  {
    path: '/',
    redirect: '/chat',
  },
  {
    path: '/chat/:id?',
    name: 'chat',
    component: () => import('./views/ChatView.vue'),
    meta: { title: '智能助手', subtitle: '多模型对话 · 知识库增强检索（RAG）· 流式输出' },
  },
  {
    path: '/knowledge',
    name: 'knowledge',
    component: () => import('./views/KnowledgeView.vue'),
    meta: { title: '知识库', subtitle: '文档解析、向量检索与按角色的密级访问控制' },
  },
  {
    path: '/reports',
    name: 'reports',
    component: () => import('./views/ReportsView.vue'),
    meta: { title: '报表中心', subtitle: '每日经营简报：预计算指标 + 大模型解读 + 数字回填校验' },
  },
  {
    path: '/monitor',
    name: 'monitor',
    component: () => import('./views/MonitorView.vue'),
    meta: { title: '监控面板', subtitle: '数据质量巡检 · 告警去重 · 任务执行 · 服务健康' },
  },
  {
    path: '/admin',
    name: 'admin',
    component: () => import('./views/AdminView.vue'),
    meta: { title: '系统管理', subtitle: '用户与角色 · 通知渠道 · 故障演练 · 审计日志', minRole: 'admin' },
  },
  { path: '/:pathMatch(.*)*', redirect: '/chat' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach((to) => {
  const loggedIn = Boolean(auth.accessToken && auth.user)
  if (to.meta.public) {
    return loggedIn ? { path: '/chat' } : true
  }
  if (!loggedIn) {
    return { path: '/login', query: to.fullPath !== '/chat' ? { redirect: to.fullPath } : {} }
  }
  if (to.meta.minRole && !hasRole(auth.user, to.meta.minRole)) {
    return { path: '/chat' }
  }
  return true
})

export default router
