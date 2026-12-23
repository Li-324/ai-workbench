import { reactive } from 'vue'

export const toasts = reactive([])
let seq = 0

function push(type, message, timeout = 3800) {
  const id = ++seq
  toasts.push({ id, type, message })
  if (timeout) setTimeout(() => dismiss(id), timeout)
}

export function dismiss(id) {
  const i = toasts.findIndex((t) => t.id === id)
  if (i >= 0) toasts.splice(i, 1)
}

export const toast = {
  success: (m) => push('success', m),
  error: (m) => push('error', m, 5600),
  info: (m) => push('info', m),
  warning: (m) => push('warning', m, 4800),
}
