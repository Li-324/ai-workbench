<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { auth, logout } from './api'
import { ROLE_LABEL, hasRole } from './roles'
import { toasts, dismiss } from './toast'

const route = useRoute()
const router = useRouter()

const icons = {
  chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  book: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg>',
  report: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>',
  monitor: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>',
  admin: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/></svg>',
  check: '<svg class="t-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>',
  error: '<svg class="t-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>',
  warning: '<svg class="t-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
  info: '<svg class="t-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
}

const navItems = computed(() => {
  const items = [
    { to: '/chat', label: '智能助手', icon: icons.chat },
    { to: '/knowledge', label: '知识库', icon: icons.book },
    { to: '/reports', label: '报表中心', icon: icons.report },
    { to: '/monitor', label: '监控面板', icon: icons.monitor },
  ]
  if (hasRole(auth.user, 'admin')) items.push({ to: '/admin', label: '系统管理', icon: icons.admin })
  return items
})

const initials = computed(() => {
  const n = auth.user?.display_name || auth.user?.username || 'U'
  return n.slice(0, 1).toUpperCase()
})

async function onLogout() {
  await logout()
  router.push('/login')
}
</script>

<template>
  <div v-if="route.meta.public" class="public-shell">
    <router-view />
    <div class="toast-host" aria-live="polite">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="`toast-${t.type}`">
        <span v-html="icons[t.type] || icons.info"></span>
        <span class="grow">{{ t.message }}</span>
        <button class="t-close" aria-label="关闭提示" @click="dismiss(t.id)">×</button>
      </div>
    </div>
  </div>

  <div v-else class="app-shell">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-mark">IW</div>
        <div>
          <div class="brand-name">Insight Workbench</div>
          <div class="brand-sub">企业级 AI 工作台</div>
        </div>
      </div>
      <nav class="nav" aria-label="主导航">
        <div class="nav-section">工作区</div>
        <router-link
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="nav-item"
          :class="{ active: route.path.startsWith(item.to) }"
        >
          <span class="nav-icon" v-html="item.icon"></span>
          <span>{{ item.label }}</span>
        </router-link>
      </nav>
      <div class="sidebar-foot">
        <div class="user-card">
          <div class="avatar">{{ initials }}</div>
          <div class="user-meta">
            <div class="user-name">{{ auth.user?.display_name || auth.user?.username }}</div>
            <div class="user-role">{{ ROLE_LABEL[auth.user?.role] || auth.user?.role }} · @{{ auth.user?.username }}</div>
          </div>
        </div>
        <button class="btn btn-ghost btn-sm btn-block" @click="onLogout">退出登录</button>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <div>
          <h1 class="page-title">{{ route.meta.title }}</h1>
          <p class="page-subtitle">{{ route.meta.subtitle }}</p>
        </div>
        <div class="topbar-right">
          <span class="pill">{{ ROLE_LABEL[auth.user?.role] || auth.user?.role }}</span>
        </div>
      </header>
      <main class="content">
        <router-view />
      </main>
    </div>

    <div class="toast-host" aria-live="polite">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="`toast-${t.type}`">
        <span v-html="icons[t.type] || icons.info"></span>
        <span class="grow">{{ t.message }}</span>
        <button class="t-close" aria-label="关闭提示" @click="dismiss(t.id)">×</button>
      </div>
    </div>
  </div>
</template>
