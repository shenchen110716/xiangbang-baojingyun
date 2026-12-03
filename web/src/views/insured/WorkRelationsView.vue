<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { listInsured } from '@/api/insured'
import type { InsuredPerson } from '@/api/types'
import { insuredStatusLabel } from '@/utils/format'
import PageCard from '@/components/PageCard.vue'
import FilterBar from '@/components/FilterBar.vue'
import TablePagination from '@/components/TablePagination.vue'
import { usePagedList } from '@/composables/usePagedList'
import { downloadCsv } from '@/utils/download'
import { matchesMaskedIdNumber } from '@/utils/idNumber'
import EmployeeDetailDialog from './EmployeeDetailDialog.vue'
import EmployeeEditorDialog from './EmployeeEditorDialog.vue'

const loading = ref(true)
const list = ref<InsuredPerson[]>([])
const search = ref('')

async function load() {
  loading.value = true
  try {
    list.value = await listInsured()
  } finally {
    loading.value = false
  }
}
onMounted(load)

const filtered = computed(() => {
  if (!search.value) return list.value
  const q = search.value.trim().toLowerCase()
  // 身份证号是打码的，整号粘进来用 includes 必然匹配不上，和参保员工列表同一条毛病
  return list.value.filter((x) => matchesMaskedIdNumber(x.id_number || '', q)
    || [x.name, x.enterprise_name, x.actual_employer_name, x.position_name].some((v) => (v || '').toLowerCase().includes(q)))
})
const { page, pageSize, total: pagedTotal, paged } = usePagedList(filtered)

const detailVisible = ref(false)
const editorVisible = ref(false)
const activePerson = ref<InsuredPerson | null>(null)
function openDetail(item: InsuredPerson) {
  activePerson.value = item
  detailVisible.value = true
}
function openEditor(item: InsuredPerson | null) {
  activePerson.value = item
  editorVisible.value = true
}
function editFromDetail() {
  detailVisible.value = false
  editorVisible.value = true
}

function exportCsv() {
  const header = ['被保险人', '投保单位', '实际工作单位', '岗位', '职业类别', '保险方案', '状态']
  const rows = filtered.value.map((p) => [p.name, p.enterprise_name, p.actual_employer_name, p.position_name, p.occupation_class, p.plan_name, insuredStatusLabel(p).text])
  downloadCsv([header, ...rows], `响帮帮无忧保-劳动关系-${Date.now()}.csv`)
}
</script>

<template>
  <div v-loading="loading" class="work-relations-view">
    <PageCard title="劳动关系与保障历史" :count="filtered.length" hint="查看每位员工在不同岗位/保单下的参保与保障历史">
      <template #actions>
        <el-button @click="exportCsv">导出关系</el-button>
        <el-button type="primary" @click="openEditor(null)">＋ 新增员工关系</el-button>
      </template>
      <div class="filter-row"><FilterBar v-model:search="search" /></div>
      <el-table :data="paged" size="small" max-height="560">
        <el-table-column label="被保险人" min-width="130">
          <template #default="{ row }">
            <div>{{ row.name }}</div>
            <small class="muted">{{ row.id_number }}</small>
          </template>
        </el-table-column>
        <!-- 列合并对齐参保员工列表：投保/实际单位、岗位/类别各合一列，方案下带保单号 -->
        <el-table-column label="投保单位" min-width="140">
          <template #default="{ row }">
            <div>{{ row.enterprise_name || '—' }}</div>
            <small class="muted">{{ row.actual_employer_name || '—' }}</small>
          </template>
        </el-table-column>
        <el-table-column label="岗位/类别" min-width="120">
          <template #default="{ row }">{{ row.position_name || '—' }} · {{ row.occupation_class }}</template>
        </el-table-column>
        <el-table-column label="保险方案/保单" min-width="150">
          <template #default="{ row }">
            <div>{{ row.plan_name || '未绑定' }}</div>
            <small class="muted">{{ row.policy_no || '尚未出单' }}</small>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }"><el-tag size="small" :type="insuredStatusLabel(row).type">{{ insuredStatusLabel(row).text }}</el-tag></template>
        </el-table-column>
        <el-table-column label="操作" width="160" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">查看关系记录</el-button>
            <el-button link type="primary" size="small" @click="openEditor(row)">编辑</el-button>
          </template>
        </el-table-column>
      </el-table>
      <TablePagination v-model:page="page" v-model:page-size="pageSize" :total="pagedTotal" />
    </PageCard>

    <EmployeeDetailDialog v-model="detailVisible" :person="activePerson" @edit="editFromDetail" @toggle-status="detailVisible = false" />
    <EmployeeEditorDialog v-model="editorVisible" :person="activePerson" @saved="load" />
  </div>
</template>

<style scoped>
.work-relations-view {
  display: grid;
  gap: 18px;
}
.filter-row {
  padding: 0 20px 14px;
}
.muted {
  color: var(--el-text-color-placeholder);
  font-size: 12px;
}
</style>
