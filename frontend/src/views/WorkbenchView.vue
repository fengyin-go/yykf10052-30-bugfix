<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th v-for="column in detailFields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td v-for="column in detailFields" :key="column" :data-testid="`cell-${row.id}-${column}`">
            {{ displayValue(row[column]) }}
          </td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + detailFields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <label v-for="field in extraFields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="backfillRow" class="modal-backdrop" data-testid="backfill-modal">
      <form class="modal" @submit.prevent="submitBackfill">
        <h3>{{ meta.backfill?.action }}{{ meta.entity }}（{{ backfillRow.额度编号 ?? backfillRow.id }}）</h3>
        <p class="page-desc">旧额度文本：{{ backfillRow.原始日剩余量 ?? '—' }}；处置标识：{{ backfillRow.处置标识 ?? '—' }}</p>
        <label v-for="field in backfillFields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input
            v-model="backfillValues[field]"
            :data-testid="`backfill-${field}`"
            :inputmode="field === meta.backfill?.valueField ? 'numeric' : 'text'"
          />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="backfillRow = null">取消</button>
          <button class="btn primary" data-testid="submit-backfill" type="submit" :disabled="backfilling">
            {{ backfilling ? '提交中…' : '确认补录' }}
          </button>
        </div>
      </form>
    </div>

    <p v-if="notice" class="receipt" data-testid="receipt" role="status">{{ notice }}</p>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const notice = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const detailFields = meta.detailFields ?? []
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const extraFields = ['额度编号', '处置标识'].filter(
  (field) => meta.key === 'request' || meta.key === 'limit',
)
const backfillRow = ref<EntryRow | null>(null)
const backfillValues = ref<Record<string, string>>({})
const backfilling = ref(false)
const backfillFields = [meta.backfill?.valueField ?? '补录值', meta.backfill?.basisField ?? '补录依据']

function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (Array.isArray(value)) {
    return value
      .map((item) =>
        typeof item === 'object' && item !== null
          ? `${item.值 ?? item.补录值 ?? ''}（${item.状态 ?? ''}）`
          : String(item),
      )
      .join('；')
  }
  return String(value)
}
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  for (const field of extraFields) createValues.value[field] = ''
  errorMessage.value = ''
  notice.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    notice.value = result.entry?.['受理结果'] ? String(result.entry['受理结果']) : result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

function openBackfill(row: EntryRow) {
  backfillRow.value = row
  backfillValues.value = Object.fromEntries(backfillFields.map((field) => [field, '']))
  errorMessage.value = ''
  notice.value = ''
}

async function submitBackfill() {
  if (!backfillRow.value) return
  backfilling.value = true
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(backfillRow.value.id), meta.backfill?.action ?? '补录', {
      补录值: backfillValues.value[backfillFields[0]],
      依据: backfillValues.value[backfillFields[1]],
      提交人: '管理员',
    })
    if (!result.ok) throw new Error(result.message)
    backfillRow.value = null
    notice.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '补录失败'
  } finally {
    backfilling.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  if (meta.backfill && action === meta.backfill.action) {
    openBackfill(row)
    return
  }
  errorMessage.value = ''
  notice.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    notice.value = result.entry?.['受理结果'] ? String(result.entry['受理结果']) : result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
