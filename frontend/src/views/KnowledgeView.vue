<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, auth, fmtBytes, fmtDateTime } from '../api'
import { hasRole } from '../roles'
import { toast } from '../toast'

const docs = ref([])
const visibleRoles = ref([])
const extensions = ref([])
const loading = ref(true)
const canManage = computed(() => hasRole(auth.user, 'analyst'))

// 上传
const fileInput = ref(null)
const file = ref(null)
const title = ref('')
const minRole = ref('viewer')
const uploading = ref(false)
const dragging = ref(false)

// 检索测试
const query = ref('')
const searching = ref(false)
const searched = ref(false)
const results = ref([])

const ROLE_LABEL = { viewer: '全员可见', analyst: '分析师及以上', admin: '仅管理员' }
const ROLE_BADGE = { viewer: 'badge-neutral', analyst: 'badge-blue', admin: 'badge-violet' }

function statusBadge(doc) {
  if (doc.status === 'ready') return { cls: 'badge-green', text: '已就绪' }
  if (doc.status === 'failed') return { cls: 'badge-red', text: '解析失败' }
  return { cls: 'badge-amber', text: '处理中' }
}

async function loadDocs() {
  loading.value = true
  try {
    const data = await api('/api/knowledge/documents')
    docs.value = data.documents || []
    visibleRoles.value = data.visible_roles || []
    extensions.value = data.upload_extensions || []
  } catch (e) {
    toast.error(e.message || '加载文档失败')
  } finally {
    loading.value = false
  }
}

function pickFile(f) {
  if (!f) return
  file.value = f
  if (!title.value.trim()) title.value = f.name.replace(/\.[^.]+$/, '')
}

function onFileChange(e) {
  pickFile(e.target.files?.[0])
  e.target.value = ''
}

function onDrop(e) {
  dragging.value = false
  pickFile(e.dataTransfer?.files?.[0])
}

function resetForm() {
  file.value = null
  title.value = ''
  minRole.value = 'viewer'
}

async function submitUpload() {
  if (!file.value) {
    toast.warning('请先选择要上传的文件')
    return
  }
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', file.value)
    fd.append('title', title.value.trim())
    fd.append('min_role', minRole.value)
    const doc = await api('/api/knowledge/documents', { method: 'POST', body: fd })
    if (doc.status === 'ready') {
      toast.success(`《${doc.title}》已入库：${doc.chunk_count} 个知识分块`)
      resetForm()
    } else {
      toast.error(`《${doc.title}》解析失败：${doc.error || '未知错误'}`)
    }
    await loadDocs()
  } catch (e) {
    toast.error(e.message || '上传失败')
  } finally {
    uploading.value = false
  }
}

async function doSearch() {
  const q = query.value.trim()
  if (!q) return
  searching.value = true
  searched.value = false
  try {
    const data = await api('/api/knowledge/search', { method: 'POST', body: { query: q, top_k: 5 } })
    results.value = data.results || []
    searched.value = true
  } catch (e) {
    toast.error(e.message || '检索失败')
  } finally {
    searching.value = false
  }
}

async function removeDoc(doc) {
  if (!window.confirm(`确定删除《${doc.title}》吗？其向量分块会一并删除。`)) return
  try {
    await api(`/api/knowledge/documents/${doc.id}`, { method: 'DELETE' })
    toast.success('文档已删除')
    await loadDocs()
  } catch (e) {
    toast.error(e.message || '删除失败')
  }
}

async function reindexDoc(doc) {
  try {
    const res = await api(`/api/knowledge/documents/${doc.id}/reindex`, { method: 'POST' })
    toast.success(`《${res.title}》已重建索引：${res.chunk_count} 个分块`)
    await loadDocs()
  } catch (e) {
    toast.error(e.message || '重建索引失败')
  }
}

onMounted(loadDocs)
</script>

<template>
  <div class="stack">
    <div class="upload-grid">
      <!-- 上传 -->
      <div v-if="canManage" class="card">
        <div class="card-head">
          <div>
            <div class="card-title">上传文档</div>
            <div class="card-desc">自动解析 → 按章节切块 → 向量化入库；相同内容自动去重</div>
          </div>
        </div>
        <div class="card-body stack" style="gap: 12px">
          <label
            class="dropzone"
            :class="{ dragging }"
            @dragover.prevent="dragging = true"
            @dragleave.prevent="dragging = false"
            @drop.prevent="onDrop"
          >
            <input ref="fileInput" type="file" :accept="extensions.join(',')" @change="onFileChange" />
            <span class="dropzone-icon">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="17 8 12 3 7 8" /><line x1="12" y1="3" x2="12" y2="15" /></svg>
            </span>
            <span class="grow">
              <span class="dz-title">{{ file ? file.name : '点击选择或拖拽文件到此处' }}</span>
              <span class="dz-sub">
                {{ file ? `${fmtBytes(file.size)} · 点击可重新选择` : `支持 ${extensions.join(' / ') || '.txt .md .pdf .docx'}，单个文件 ≤ 10 MB` }}
              </span>
            </span>
          </label>
          <div class="form-inline">
            <div class="field" style="flex: 1.4">
              <label class="label" for="kb-title">文档标题（可选）</label>
              <input id="kb-title" v-model="title" class="input" type="text" placeholder="默认使用文件名" maxlength="200" />
            </div>
            <div class="field">
              <label class="label" for="kb-role">可见范围（密级）</label>
              <select id="kb-role" v-model="minRole" class="select">
                <option value="viewer">全员可见</option>
                <option value="analyst">分析师及以上</option>
                <option value="admin">仅管理员</option>
              </select>
            </div>
            <button class="btn btn-primary" :disabled="uploading || !file" @click="submitUpload">
              <span v-if="uploading" class="spinner"></span>
              {{ uploading ? '解析入库中…' : '上传并入库' }}
            </button>
          </div>
        </div>
      </div>

      <div v-else class="card">
        <div class="card-head">
          <div>
            <div class="card-title">知识库权限</div>
            <div class="card-desc">当前角色：普通成员（viewer）</div>
          </div>
        </div>
        <div class="card-body">
          <div class="empty" style="padding: 10px 6px">
            <div class="empty-mark">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2" /><path d="M7 11V7a5 5 0 0 1 10 0v4" /></svg>
            </div>
            <strong>只读访问</strong>
            <span>你可以检索「全员可见」的知识库文档并用于对话引用；上传、重建索引与删除需要数据分析师（analyst）及以上角色。</span>
          </div>
        </div>
      </div>

      <!-- 检索测试 -->
      <div class="card">
        <div class="card-head">
          <div>
            <div class="card-title">检索测试</div>
            <div class="card-desc">输入问题，查看向量检索命中的分块与相似度（已按当前角色过滤密级）</div>
          </div>
        </div>
        <div class="card-body">
          <div class="row">
            <input
              v-model="query"
              class="input grow"
              type="text"
              placeholder="例如：出差住宿标准是多少？"
              @keydown.enter="doSearch"
            />
            <button class="btn btn-subtle" :disabled="searching || !query.trim()" @click="doSearch">
              <span v-if="searching" class="spinner"></span>
              检索
            </button>
          </div>
          <div v-if="searched && !results.length" class="empty small" style="padding: 18px 6px">
            未命中任何分块（当前角色可见范围内没有相关内容）
          </div>
          <div v-if="results.length" class="search-results">
            <div v-for="(r, i) in results" :key="`${r.document_id}-${r.chunk_index}`" class="result-item">
              <div class="result-head">
                <span class="score">#{{ i + 1 }} · {{ Number(r.score).toFixed(3) }}</span>
                <span class="strong">{{ r.title }}</span>
                <span v-if="r.section" class="badge badge-neutral">{{ r.section }}</span>
              </div>
              <div class="result-content">{{ r.content }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 文档列表 -->
    <div class="card">
      <div class="card-head">
        <div>
          <div class="card-title">知识库文档</div>
          <div class="card-desc">
            共 {{ docs.length }} 篇 · 当前角色可见密级：{{ visibleRoles.join(' / ') || '-' }}（密级由低到高：viewer → analyst → admin）
          </div>
        </div>
        <div class="card-actions">
          <button class="btn btn-outline btn-sm" :disabled="loading" @click="loadDocs">刷新</button>
        </div>
      </div>
      <div class="card-body">
        <div v-if="loading" class="empty"><span class="spinner spinner-lg"></span></div>
        <div v-else-if="!docs.length" class="empty">
          <div class="empty-mark">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z" /><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z" /></svg>
          </div>
          <strong>还没有文档</strong>
          <span>上传制度、手册等资料后即可在对话中引用</span>
        </div>
        <div v-else class="table-wrap">
          <table class="table">
            <thead>
              <tr>
                <th>文档</th>
                <th>可见范围</th>
                <th class="num">分块数</th>
                <th class="num">大小</th>
                <th>状态</th>
                <th>上传者</th>
                <th>更新时间</th>
                <th v-if="canManage">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="d in docs" :key="d.id">
                <td>
                  <div class="strong">{{ d.title }}</div>
                  <div class="tiny muted">{{ d.filename }}</div>
                  <div v-if="d.status === 'failed' && d.error" class="tiny" style="color: var(--critical-text); margin-top: 2px">{{ d.error }}</div>
                </td>
                <td><span class="badge" :class="ROLE_BADGE[d.min_role]">{{ ROLE_LABEL[d.min_role] || d.min_role }}</span></td>
                <td class="num">{{ d.chunk_count }}</td>
                <td class="num">{{ fmtBytes(d.size_bytes) }}</td>
                <td><span class="badge" :class="statusBadge(d).cls"><span class="dot"></span>{{ statusBadge(d).text }}</span></td>
                <td>{{ d.uploaded_by || '-' }}</td>
                <td class="nowrap">{{ fmtDateTime(d.updated_at) }}</td>
                <td v-if="canManage">
                  <div class="cell-actions">
                    <button class="btn btn-ghost btn-sm" @click="reindexDoc(d)">重建索引</button>
                    <button class="btn btn-danger btn-sm" @click="removeDoc(d)">删除</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>
