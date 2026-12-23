import { reactive } from 'vue'

const ACCESS_KEY = 'iw_access_token'
const REFRESH_KEY = 'iw_refresh_token'
const USER_KEY = 'iw_user'

function readUser() {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
  } catch {
    return null
  }
}

export const auth = reactive({
  accessToken: localStorage.getItem(ACCESS_KEY) || '',
  refreshToken: localStorage.getItem(REFRESH_KEY) || '',
  user: readUser(),
})

export function setAuth(data) {
  auth.accessToken = data.access_token
  auth.refreshToken = data.refresh_token
  auth.user = data.user
  localStorage.setItem(ACCESS_KEY, data.access_token)
  localStorage.setItem(REFRESH_KEY, data.refresh_token)
  localStorage.setItem(USER_KEY, JSON.stringify(data.user))
}

export function clearAuth() {
  auth.accessToken = ''
  auth.refreshToken = ''
  auth.user = null
  localStorage.removeItem(ACCESS_KEY)
  localStorage.removeItem(REFRESH_KEY)
  localStorage.removeItem(USER_KEY)
}

export class ApiError extends Error {
  constructor(message, status = 0, payload = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.payload = payload
  }
}

let refreshPromise = null

export async function refreshAccessToken() {
  if (!auth.refreshToken) throw new ApiError('登录已过期，请重新登录', 401)
  if (!refreshPromise) {
    refreshPromise = (async () => {
      let resp
      try {
        resp = await fetch('/api/auth/refresh', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ refresh_token: auth.refreshToken }),
        })
      } catch {
        throw new ApiError('网络异常，无法刷新登录状态', 0)
      }
      if (!resp.ok) {
        clearAuth()
        throw new ApiError('登录已过期，请重新登录', 401)
      }
      const data = await resp.json()
      setAuth(data)
      return data
    })().finally(() => {
      refreshPromise = null
    })
  }
  return refreshPromise
}

async function toApiError(resp) {
  let detail = `请求失败（HTTP ${resp.status}）`
  let payload = null
  try {
    payload = await resp.json()
    if (payload && payload.detail) {
      detail = typeof payload.detail === 'string' ? payload.detail : JSON.stringify(payload.detail)
    }
  } catch {
    /* ignore */
  }
  return new ApiError(detail, resp.status, payload)
}

export async function api(path, { method = 'GET', body, headers = {}, needAuth = true, retry = true } = {}) {
  const opts = { method, headers: { ...headers } }
  if (body instanceof FormData) {
    opts.body = body
  } else if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json'
    opts.body = JSON.stringify(body)
  }
  if (needAuth && auth.accessToken) opts.headers['Authorization'] = `Bearer ${auth.accessToken}`

  let resp
  try {
    resp = await fetch(path, opts)
  } catch {
    throw new ApiError('网络异常，请检查服务是否可用', 0)
  }
  if (resp.status === 401 && needAuth && retry && auth.refreshToken) {
    await refreshAccessToken()
    return api(path, { method, body, headers, needAuth, retry: false })
  }
  if (!resp.ok) throw await toApiError(resp)
  if (resp.status === 204) return null
  const ct = resp.headers.get('content-type') || ''
  if (ct.includes('application/json')) return resp.json()
  return resp.text()
}

/** POST 聊天流（SSE over fetch），逐个回调事件；抛出 ApiError 或 AbortError。 */
export async function sendChatStream(convId, payload, signal, onEvent) {
  const url = `/api/chat/conversations/${convId}/messages/stream`
  const doFetch = () =>
    fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${auth.accessToken}`,
      },
      body: JSON.stringify(payload),
      signal,
    })

  let resp = await doFetch()
  if (resp.status === 401 && auth.refreshToken) {
    await refreshAccessToken()
    resp = await doFetch()
  }
  if (!resp.ok) throw await toApiError(resp)
  if (!resp.body) throw new ApiError('浏览器不支持流式响应', 0)

  const reader = resp.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let idx
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      for (const line of frame.split('\n')) {
        const t = line.trim()
        if (!t.startsWith('data:')) continue
        try {
          onEvent(JSON.parse(t.slice(5).trim()))
        } catch (e) {
          console.warn('无法解析 SSE 帧', e)
        }
      }
    }
  }
}

export async function logout() {
  try {
    if (auth.refreshToken) {
      await api('/api/auth/logout', {
        method: 'POST',
        body: { refresh_token: auth.refreshToken },
        needAuth: false,
        retry: false,
      })
    }
  } catch {
    /* 忽略登出接口失败，本地清理即可 */
  }
  clearAuth()
}

// ---------- 展示辅助 ----------
export function fmtDateTime(iso, withSeconds = false) {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const pad = (n) => String(n).padStart(2, '0')
  const base = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
  return withSeconds ? `${base}:${pad(d.getSeconds())}` : base
}

export function fmtTime(iso) {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const pad = (n) => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

export function fmtNumber(v, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—'
  return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function fmtPct(v, digits = 1, signed = true) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—'
  const n = Number(v)
  const sign = signed && n > 0 ? '+' : ''
  return `${sign}${n.toFixed(digits)}%`
}

export function fmtBytes(n) {
  if (n === null || n === undefined) return '-'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}
