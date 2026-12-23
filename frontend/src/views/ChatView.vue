<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, fmtDateTime, sendChatStream } from '../api'
import { toast } from '../toast'
import MarkdownView from '../components/MarkdownView.vue'

const route = useRoute()
const router = useRouter()

const conversations = ref([])
const activeId = ref(null)
const messages = ref([])
const models = ref([])
const selectedModel = ref('')
const ragEnabled = ref(true)
const input = ref('')
const sending = ref(false)
const loadingList = ref(true)
const loadingConv = ref(false)

const scrollRef = ref(null)
const textareaRef = ref(null)
let abortCtrl = null
let stickToBottom = true

const activeConv = computed(() => conversations.value.find((c) => c.id === activeId.value) || null)
const currentModelMeta = computed(() => models.value.find((m) => m.id === selectedModel.value) || null)

const suggestions = [
  { tag: '知识库问答', prompt: '出差住宿标准是多少？请按职级说明。' },
  { tag: '知识库问答', prompt: '数据泄露或安全事件应在多长时间内上报？' },
  { tag: '制度解读', prompt: '信贷业务的不良率关注线和预警线分别是多少？' },
  { tag: '通用助手', prompt: '用三句话说明你能帮我做什么。' },
]

function scrollToBottom(force = false) {
  if (!force && !stickToBottom) return
  nextTick(() => {
    const el = scrollRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

function onScroll() {
  const el = scrollRef.value
  if (!el) return
  stickToBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80
}

function autoGrow() {
  const el = textareaRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 160) + 'px'
}

function updateConvMeta(convId, patch) {
  const c = conversations.value.find((x) => x.id === convId)
  if (c) Object.assign(c, patch)
}

function bubbleToTop(convId) {
  const idx = conversations.value.findIndex((c) => c.id === convId)
  if (idx > 0) {
    const [c] = conversations.value.splice(idx, 1)
    conversations.value.unshift(c)
  }
}

function mapServerMessage(m) {
  return {
    id: m.id,
    role: m.role,
    content: m.content,
    citations: m.citations || [],
    model: m.model,
    latency_ms: m.latency_ms,
    usage: m.prompt_tokens || m.completion_tokens ? { prompt_tokens: m.prompt_tokens, completion_tokens: m.completion_tokens } : null,
    streaming: false,
    error: '',
  }
}

async function loadConversations() {
  loadingList.value = true
  try {
    const data = await api('/api/chat/conversations')
    conversations.value = data.conversations || []
  } catch (e) {
    toast.error(e.message || '加载对话列表失败')
  } finally {
    loadingList.value = false
  }
}

async function openConversation(id, { fromRoute = false } = {}) {
  if (!id || (id === activeId.value && !fromRoute)) return
  if (sending.value) stopStream()
  loadingConv.value = true
  try {
    const detail = await api(`/api/chat/conversations/${id}`)
    activeId.value = detail.id
    messages.value = (detail.messages || []).map(mapServerMessage)
    selectedModel.value = detail.model || selectedModel.value
    ragEnabled.value = Boolean(detail.rag_enabled)
    updateConvMeta(detail.id, { title: detail.title, model: detail.model, rag_enabled: detail.rag_enabled })
    if (!fromRoute) router.replace({ name: 'chat', params: { id: detail.id } })
    stickToBottom = true
    scrollToBottom(true)
  } catch (e) {
    if (e.status === 404) {
      toast.warning('对话不存在或已被删除')
      router.replace({ name: 'chat' })
      await bootSelection()
    } else {
      toast.error(e.message || '加载对话失败')
    }
  } finally {
    loadingConv.value = false
  }
}

async function createConversation() {
  const conv = await api('/api/chat/conversations', {
    method: 'POST',
    body: { model: selectedModel.value || undefined, rag_enabled: ragEnabled.value },
  })
  conversations.value.unshift(conv)
  activeId.value = conv.id
  messages.value = []
  router.replace({ name: 'chat', params: { id: conv.id } })
  nextTick(() => textareaRef.value?.focus())
  return conv
}

async function newConversation() {
  if (sending.value) stopStream()
  try {
    await createConversation()
  } catch (e) {
    toast.error(e.message || '新建对话失败')
  }
}

async function bootSelection() {
  if (route.params.id) {
    const id = Number(route.params.id)
    if (conversations.value.some((c) => c.id === id)) {
      await openConversation(id, { fromRoute: true })
      return
    }
  }
  if (conversations.value.length) {
    await openConversation(conversations.value[0].id)
  } else {
    try {
      await createConversation()
    } catch (e) {
      toast.error(e.message || '初始化对话失败')
    }
  }
}

async function persistConvSettings() {
  if (!activeId.value) return
  try {
    const c = await api(`/api/chat/conversations/${activeId.value}`, {
      method: 'PATCH',
      body: { model: selectedModel.value, rag_enabled: ragEnabled.value },
    })
    updateConvMeta(activeId.value, { model: c.model, rag_enabled: c.rag_enabled })
  } catch (e) {
    toast.error(e.message || '保存设置失败')
  }
}

function stopStream() {
  if (abortCtrl) abortCtrl.abort()
}

async function send(preset) {
  const content = (typeof preset === 'string' ? preset : input.value).trim()
  if (!content || sending.value || loadingConv.value) return
  if (!activeId.value) {
    try {
      await createConversation()
    } catch (e) {
      toast.error(e.message || '新建对话失败')
      return
    }
  }
  const convId = activeId.value
  input.value = ''
  nextTick(autoGrow)
  stickToBottom = true

  messages.value.push({ role: 'user', content, citations: [] })
  const asst = reactive({
    role: 'assistant',
    content: '',
    citations: [],
    streaming: true,
    error: '',
    partial: false,
    model: selectedModel.value,
    latency_ms: 0,
    usage: null,
  })
  messages.value.push(asst)
  sending.value = true
  abortCtrl = new AbortController()
  scrollToBottom(true)

  try {
    await sendChatStream(
      convId,
      { content, model: selectedModel.value, rag_enabled: ragEnabled.value },
      abortCtrl.signal,
      (ev) => {
        if (ev.type === 'start') {
          updateConvMeta(convId, { title: ev.title, model: ev.model, rag_enabled: ev.rag_enabled })
          bubbleToTop(convId)
        } else if (ev.type === 'citations') {
          asst.citations = ev.citations || []
          scrollToBottom()
        } else if (ev.type === 'delta') {
          asst.content += ev.content
          scrollToBottom()
        } else if (ev.type === 'error') {
          asst.error = ev.message || '生成失败'
        } else if (ev.type === 'done') {
          asst.streaming = false
          asst.id = ev.message_id || undefined
          asst.model = ev.model || asst.model
          asst.latency_ms = ev.latency_ms || 0
          asst.usage = ev.usage || null
          asst.partial = Boolean(ev.partial)
          if (ev.title) updateConvMeta(convId, { title: ev.title })
        }
      },
    )
  } catch (e) {
    if (e?.name === 'AbortError') {
      asst.error = '已停止生成'
      asst.partial = Boolean(asst.content)
    } else {
      asst.error = e?.message || '请求失败，请稍后重试'
    }
  } finally {
    asst.streaming = false
    sending.value = false
    abortCtrl = null
    scrollToBottom()
  }
}

function onKeydown(e) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}

async function removeConversation(conv, ev) {
  ev?.stopPropagation()
  if (!window.confirm(`确定删除对话「${conv.title}」吗？`)) return
  try {
    await api(`/api/chat/conversations/${conv.id}`, { method: 'DELETE' })
    conversations.value = conversations.value.filter((c) => c.id !== conv.id)
    if (activeId.value === conv.id) {
      if (sending.value) stopStream()
      activeId.value = null
      messages.value = []
      if (conversations.value.length) await openConversation(conversations.value[0].id)
      else await createConversation()
    }
    toast.success('对话已删除')
  } catch (e) {
    toast.error(e.message || '删除失败')
  }
}

watch(
  () => route.params.id,
  (id) => {
    if (id === undefined) return
    const num = Number(id)
    if (Number.isFinite(num) && num !== activeId.value) openConversation(num, { fromRoute: true })
  },
)

onMounted(async () => {
  try {
    const data = await api('/api/chat/models')
    models.value = data.models || []
    selectedModel.value = data.default || models.value[0]?.id || ''
  } catch (e) {
    toast.error(e.message || '加载模型列表失败')
  }
  await loadConversations()
  await bootSelection()
})

onBeforeUnmount(() => {
  if (abortCtrl) abortCtrl.abort()
})
</script>

<template>
  <div class="chat-layout">
    <aside class="conv-panel">
      <div class="conv-head">
        <button class="btn btn-primary btn-block" @click="newConversation">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" /></svg>
          新建对话
        </button>
      </div>
      <div class="conv-list">
        <div v-if="loadingList" class="empty"><span class="spinner"></span></div>
        <div v-else-if="!conversations.length" class="empty small">还没有对话，点击上方按钮开始</div>
        <div
          v-for="c in conversations"
          :key="c.id"
          class="conv-item"
          :class="{ active: c.id === activeId }"
          role="button"
          tabindex="0"
          @click="openConversation(c.id)"
          @keydown.enter="openConversation(c.id)"
        >
          <div class="conv-body">
            <div class="conv-title">{{ c.title }}</div>
            <div class="conv-meta">
              <span>{{ c.rag_enabled ? 'RAG' : '直连' }}</span>
              <span>·</span>
              <span>{{ fmtDateTime(c.updated_at) }}</span>
            </div>
          </div>
          <button class="conv-del" title="删除对话" aria-label="删除对话" @click="removeConversation(c, $event)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /><path d="M10 11v6M14 11v6" /></svg>
          </button>
        </div>
      </div>
    </aside>

    <section class="chat-panel">
      <div class="chat-head">
        <div class="chat-head-title" :title="activeConv?.title">{{ activeConv?.title || '新对话' }}</div>
        <div class="chat-controls">
          <select v-model="selectedModel" class="select" aria-label="选择模型" :disabled="sending" @change="persistConvSettings">
            <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }}<template v-if="m.tag"> · {{ m.tag }}</template></option>
          </select>
          <label class="switch" :title="currentModelMeta?.description || ''">
            <input v-model="ragEnabled" type="checkbox" :disabled="sending" @change="persistConvSettings" />
            <span class="switch-track"></span>
            <span>知识库增强</span>
          </label>
        </div>
      </div>

      <div ref="scrollRef" class="chat-scroll" @scroll="onScroll">
        <div v-if="loadingConv" class="empty"><span class="spinner spinner-lg"></span></div>

        <div v-else-if="!messages.length" class="welcome">
          <div class="welcome-mark">IW</div>
          <h3>有什么可以帮你？</h3>
          <p>支持多模型对话；开启「知识库增强」后，回答会优先引用企业知识库中的文档并标注来源。</p>
          <div class="suggestions">
            <button v-for="s in suggestions" :key="s.prompt" class="suggestion" @click="send(s.prompt)">
              <span class="s-tag">{{ s.tag }}</span>
              {{ s.prompt }}
            </button>
          </div>
        </div>

        <template v-else>
          <div v-for="(m, i) in messages" :key="m.id || `local-${i}`" class="msg" :class="m.role === 'user' ? 'msg-user' : 'msg-assistant'">
            <template v-if="m.role === 'assistant'">
              <div class="msg-avatar">IW</div>
              <div class="msg-main">
                <div class="bubble">
                  <div v-if="m.streaming && !m.content" class="typing"><span>正在思考</span><i></i><i></i><i></i></div>
                  <template v-else>
                    <MarkdownView :source="m.content" />
                    <span v-if="m.streaming" class="stream-cursor"></span>
                  </template>
                </div>

                <div v-if="m.error" class="msg-error" role="alert">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="10" /><line x1="12" y1="8" x2="12" y2="12" /><line x1="12" y1="16" x2="12.01" y2="16" /></svg>
                  <span>{{ m.error }}<template v-if="m.partial">（已保留部分输出）</template></span>
                </div>

                <div v-if="m.citations && m.citations.length" class="citations">
                  <div class="cite-chips">
                    <span v-for="c in m.citations" :key="c.index" class="cite-chip" :title="c.snippet">
                      <span class="cite-no">[{{ c.index }}]</span>
                      <span class="cite-title">{{ c.title }}<template v-if="c.section"> · {{ c.section }}</template></span>
                    </span>
                  </div>
                  <details class="cite-details">
                    <summary>查看引用片段（{{ m.citations.length }}）</summary>
                    <div class="cite-list">
                      <div v-for="c in m.citations" :key="c.index" class="cite-item">
                        <b>[{{ c.index }}] {{ c.title }}<template v-if="c.section"> · {{ c.section }}</template></b>
                        <span class="muted">（相似度 {{ Number(c.score).toFixed(3) }}）</span>
                        <div>{{ c.snippet }}…</div>
                      </div>
                    </div>
                  </details>
                </div>

                <div v-if="!m.streaming && (m.model || m.latency_ms)" class="msg-meta">
                  <span v-if="m.model">{{ m.model }}</span>
                  <span v-if="m.latency_ms">耗时 {{ (m.latency_ms / 1000).toFixed(2) }}s</span>
                  <span v-if="m.usage && m.usage.completion_tokens">tokens {{ m.usage.prompt_tokens }} → {{ m.usage.completion_tokens }}</span>
                  <span v-if="m.partial" class="badge badge-amber">部分输出</span>
                </div>
              </div>
            </template>
            <template v-else>
              <div class="msg-main">
                <div class="bubble">{{ m.content }}</div>
              </div>
            </template>
          </div>
        </template>
      </div>

      <div class="composer">
        <div class="composer-box">
          <textarea
            ref="textareaRef"
            v-model="input"
            rows="1"
            placeholder="输入你的问题，Enter 发送，Shift + Enter 换行"
            aria-label="输入消息"
            :disabled="loadingConv"
            @input="autoGrow"
            @keydown="onKeydown"
          ></textarea>
          <button v-if="sending" class="send-btn stop" title="停止生成" aria-label="停止生成" @click="stopStream">
            <svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>
          </button>
          <button v-else class="send-btn" title="发送" aria-label="发送" :disabled="!input.trim() || loadingConv" @click="send()">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13" /><polygon points="22 2 15 22 11 13 2 9 22 2" /></svg>
          </button>
        </div>
        <div class="composer-hint">
          <span>大模型输出仅供参考，请结合引用来源与原始数据核对</span>
          <span>{{ currentModelMeta?.name || selectedModel }} · {{ ragEnabled ? '知识库增强已开启' : '未使用知识库' }}</span>
        </div>
      </div>
    </section>
  </div>
</template>
