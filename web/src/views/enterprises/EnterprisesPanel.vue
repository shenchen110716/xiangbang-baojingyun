<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as enterprisesApi from '@/api/enterprises'
import * as agentsApi from '@/api/agents'
import { getDashboard } from '@/api/dashboard'
import { recognizeBusinessLicense } from '@/api/ocr'
import type { Enterprise, Agent } from '@/api/types'
import { money, formatDateTime } from '@/utils/format'
import PageCard from '@/components/PageCard.vue'
import FilterBar from '@/components/FilterBar.vue'
import DetailModal from '@/components/DetailModal.vue'
import StatTile from '@/components/StatTile.vue'
import TablePagination from '@/components/TablePagination.vue'
import WorkUnitsPanel from './WorkUnitsPanel.vue'
import OpenApiClientsPanel from '@/views/openapi/OpenApiClientsPanel.vue'
import { usePagedList } from '@/composables/usePagedList'

const router = useRouter()
const loading = ref(true)
const list = ref<Enterprise[]>([])
const agents = ref<Agent[]>([])
const search = ref('')
const statusFilter = ref('')
const alertCount = ref(0)

async function load() {
  loading.value = true
  try {
    const [rows, dashboard] = await Promise.all([
      enterprisesApi.listEnterprises({ q: search.value || undefined, status: statusFilter.value || undefined }),
      getDashboard(),
    ])
    list.value = rows
    alertCount.value = new Set(dashboard.balance_alerts.map((a) => a.enterprise_id)).size
  } finally {
    loading.value = false
  }
}
onMounted(async () => {
  agents.value = await agentsApi.listAgents()
  load()
})

const { page, pageSize, total: pagedTotal, paged } = usePagedList(list)
const pendingCount = computed(() => list.value.filter((x) => x.status === 'pending').length)

// ---- create / edit ----
const formVisible = ref(false)
const editingId = ref<number | null>(null)
const form = reactive({
  name: '', kind: '企业', credit_code: '', contact: '', phone: '',
  agent_id: null as number | null, usage_fee_daily: 0.1, alert_days: 3,
  usage_alert_threshold: null as number | null,
})
function openCreate() {
  editingId.value = null
  Object.assign(form, { name: '', kind: '企业', credit_code: '', contact: '', phone: '', agent_id: null, usage_fee_daily: 0.1, alert_days: 3, usage_alert_threshold: null })
  ocrHint.value = ''
  formVisible.value = true
}
function openEdit(item: Enterprise) {
  editingId.value = item.id
  Object.assign(form, { name: item.name, kind: item.kind, credit_code: item.credit_code, contact: item.contact, phone: item.phone, agent_id: item.agent_id, usage_fee_daily: item.usage_fee_daily, alert_days: item.alert_days, usage_alert_threshold: item.usage_alert_threshold ?? null })
  formVisible.value = true
}

// ---- 营业执照识别：自动带出单位全称/统一社会信用代码，仅新增时提供，编辑单位不建议用照片覆盖 ----
const ocrLoading = ref(false)
const ocrHint = ref('')
async function handleLicenseFile(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  ocrLoading.value = true
  ocrHint.value = ''
  try {
    const res = await recognizeBusinessLicense(file)
    form.name = res.name
    if (res.credit_code) form.credit_code = res.credit_code
    ocrHint.value = res.mock ? '模拟识别结果，请核对后再保存' : '已识别，请核对后再保存'
  } catch (e) {
    ElMessage.error((e as Error).message || '识别失败，请手动填写')
  } finally {
    ocrLoading.value = false
  }
}
async function submitForm() {
  if (!form.name || !form.contact || !form.phone) { ElMessage.error('请填写单位名称、联系人、联系电话'); return }
  try {
    if (editingId.value) await enterprisesApi.updateEnterprise(editingId.value, form)
    else await enterprisesApi.createEnterprise(form)
    ElMessage.success('保存成功')
    formVisible.value = false
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

// ---- accounts: 单位账号（主管/操作员）统一到「单位账号管理」页管理 ----
function goManageAccounts(item: Enterprise) {
  router.push({ name: 'operators', query: { enterprise_id: item.id } })
}

// 整企业批量导出参保证明（用户反馈 2026-07-28 第 6 条："类似于导出三只松鼠这一
// 整个企业的保单"），复用 CertificateView 的 enterprise 模式，按 enterprise_id
// 过滤——这个字段稳定不会被停保清空，跟保单管理导出踩过的 policy_id 坑不是一回事。
function exportEnterpriseCertificate(item: Enterprise) {
  window.open(`/certificate/enterprise/${item.id}`, '_blank')
}

// ---- products (read-only) ----
const productsVisible = ref(false)
const productsList = ref<any[]>([])
async function openProducts(item: Enterprise) {
  productsVisible.value = true
  productsList.value = await enterprisesApi.listEnterpriseProducts(item.id)
}

// ---- 实际用工单位管理（总后台端入口，用户反馈 2026-07-30 第 1 条：总后台
// 之前完全没有新增实际用工单位的入口，只有企业自己能在岗位参保方案页管理）。
// 复用企业端同一个 WorkUnitsPanel.vue，传具体投保单位 id 表示"以平台身份
// 代管这一家单位"，不需要另开一套页面。
const workUnitsVisible = ref(false)
const workUnitsTarget = ref<Enterprise | null>(null)
function openWorkUnits(item: Enterprise) {
  workUnitsTarget.value = item
  workUnitsVisible.value = true
}

// ---- 开放平台密钥（P0 地基 AC11）：以企业为单位签发/启停 AppKey、查调用
// 日志。复用对话框承载独立面板的既有形态（同 WorkUnitsPanel）。
const openApiVisible = ref(false)
const openApiTarget = ref<Enterprise | null>(null)
function openOpenApi(item: Enterprise) {
  openApiTarget.value = item
  openApiVisible.value = true
}

async function removeEnterprise(item: Enterprise) {
  try {
    await ElMessageBox.confirm(`确定删除投保单位「${item.name}」吗？`, '删除确认', { type: 'warning' })
  } catch { return }
  try {
    await enterprisesApi.deleteEnterprise(item.id)
    ElMessage.success('已删除')
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function approveEnterprise(item: Enterprise) {
  try {
    await ElMessageBox.confirm(`确定审核通过投保单位「${item.name}」吗？通过后企业主账号将立即可以登录。`, '审核确认', { type: 'warning' })
  } catch { return }
  try {
    await enterprisesApi.setEnterpriseStatus(item.id, 'approved')
    ElMessage.success('已通过审核')
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}
</script>

<template>
  <div v-loading="loading" class="enterprises-panel">
    <div class="stat-grid">
      <StatTile label="投保单位总数" :value="list.length" />
      <StatTile label="待审核单位" :value="pendingCount" hint-type="warning" :hint="pendingCount > 0 ? '需跟进' : ''" />
      <StatTile label="余额预警单位" :value="alertCount" hint-type="danger" :hint="alertCount > 0 ? '需充值' : ''" />
    </div>

    <PageCard title="投保单位列表" :count="list.length">
      <template #actions>
        <el-button type="primary" @click="openCreate">＋ 新增投保单位</el-button>
      </template>
      <div class="filter-row">
        <FilterBar v-model:search="search" @search="load">
          <el-select v-model="statusFilter" placeholder="全部状态" clearable style="width: 140px" @change="load">
            <el-option label="待核验" value="pending" />
            <el-option label="已核验" value="approved" />
          </el-select>
        </FilterBar>
      </div>
      <el-table :data="paged" size="small">
        <el-table-column label="单位名称" min-width="170">
          <template #default="{ row }">
            <div>{{ row.name }}</div>
            <small class="muted">ID: {{ row.id }} · {{ row.kind }}</small>
          </template>
        </el-table-column>
        <el-table-column label="联系人/业务员" width="150">
          <template #default="{ row }">
            <div>{{ row.contact || '—' }}</div>
            <div class="muted">{{ row.phone || '—' }}</div>
            <div class="muted">业务员 {{ row.agent_name || '未指定' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="保费可用余额" width="135">
          <template #default="{ row }">
            <!-- 定价异常：这家企业有人定不出价，三个金额后端给的是 null（不可知）。
                 绝不能走 money()——money(null) 显示 ¥0.00，会被当成真实余额。 -->
            <template v-if="row.pricing_error">
              <div class="pricing-error">金额不可用</div>
              <small class="pricing-error">{{ row.pricing_error }}</small>
            </template>
            <template v-else>
              <div>{{ money(row.premium_balance_total) }}</div>
              <div class="muted">充值 {{ money(row.premium_recharged ?? row.premium_balance_total) }}</div>
              <div class="muted">销售保费 {{ money(row.premium_consumed ?? 0) }}</div>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="服务费可用余额" width="135">
          <template #default="{ row }">
            <div>{{ money(row.usage_available ?? row.usage_balance) }}</div>
            <div class="muted">充值 {{ money(row.usage_recharged ?? row.usage_balance) }}</div>
            <div class="muted">已用 {{ money(row.usage_consumed ?? 0) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态/申请·审批时间" width="185">
          <template #default="{ row }">
            <el-tag :type="row.status === 'pending' ? 'warning' : row.status === 'approved' ? 'success' : 'info'" size="small">
              {{ row.status === 'pending' ? '待核验' : row.status === 'approved' ? '已核验' : row.status === 'rejected' ? '已驳回' : row.status }}
            </el-tag>
            <div class="muted">申请 {{ formatDateTime(row.created_at) }}</div>
            <div class="muted">审批 {{ row.approved_at ? formatDateTime(row.approved_at) : '—' }}</div>
          </template>
        </el-table-column>
        <!-- 操作列收纳为「高频直显 + 更多下拉」。前史：按钮一度被 380px 列宽挤到
             不可见（用户反馈 2026-07-30"找不到这个操作"），后改 620px 全部平铺又
             太占位（用户反馈 2026-11-18）。低频操作必须收进显式的「更多」菜单，
             绝不允许因列宽不足被裁掉。 -->
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <el-button v-if="row.status === 'pending'" link type="success" size="small" @click="approveEnterprise(row)">审核通过</el-button>
            <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
            <el-button link type="primary" size="small" @click="goManageAccounts(row)">管理账号</el-button>
            <el-dropdown class="op-more" trigger="click">
              <el-button link type="primary" size="small">更多<el-icon class="el-icon--right"><arrow-down /></el-icon></el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item @click="openProducts(row)">参保产品</el-dropdown-item>
                  <el-dropdown-item @click="openWorkUnits(row)">实际用工单位</el-dropdown-item>
                  <el-dropdown-item @click="exportEnterpriseCertificate(row)">导出整企业保单</el-dropdown-item>
                  <el-dropdown-item @click="openOpenApi(row)">开放平台</el-dropdown-item>
                  <!-- dropdown 菜单被 teleport 到 body，scoped 样式够不着，红色只能内联 -->
                  <el-dropdown-item divided @click="removeEnterprise(row)"><span style="color: var(--el-color-danger)">删除</span></el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
      </el-table>
      <TablePagination v-model:page="page" v-model:page-size="pageSize" :total="pagedTotal" />
    </PageCard>

    <el-dialog v-model="formVisible" :title="editingId ? '编辑投保单位' : '新增投保单位'" width="520px">
      <el-form :model="form" label-width="110px">
        <el-form-item v-if="!editingId" label="营业执照">
          <input type="file" accept="image/*" @change="handleLicenseFile" />
          <div v-if="ocrLoading" class="hint">正在识别…</div>
          <div v-else-if="ocrHint" class="hint" style="color: var(--el-color-success)">{{ ocrHint }}</div>
          <div v-else class="hint">上传营业执照照片可自动带出单位名称/统一社会信用代码，也可直接手工填写</div>
        </el-form-item>
        <el-form-item label="单位名称" required><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="单位类型">
          <el-select v-model="form.kind" style="width: 100%">
            <el-option label="企业" value="企业" />
            <el-option label="HR机构" value="HR机构" />
          </el-select>
        </el-form-item>
        <el-form-item label="统一社会信用代码"><el-input v-model="form.credit_code" /></el-form-item>
        <el-form-item label="联系人" required><el-input v-model="form.contact" /></el-form-item>
        <el-form-item label="联系电话" required><el-input v-model="form.phone" /></el-form-item>
        <el-form-item label="负责业务员">
          <el-select v-model="form.agent_id" clearable placeholder="暂不指定" style="width: 100%">
            <el-option v-for="a in agents" :key="a.id" :label="a.name" :value="a.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="日均使用费">
          <el-input-number v-model="form.usage_fee_daily" :min="0" :step="0.1" />
        </el-form-item>
        <el-form-item label="余额预警天数">
          <el-input-number v-model="form.alert_days" :min="3" :max="7" />
        </el-form-item>
        <!-- review-p2 M5：开放平台 balance.low 预警阈值（仅编辑时展示；创建接口不含此字段） -->
        <el-form-item v-if="editingId" label="开放平台预警阈值">
          <el-input-number v-model="form.usage_alert_threshold" :min="0" :step="10" placeholder="未启用" />
          <div class="hint">服务费可用余额跌破该金额时，向该企业开放平台回调地址投递 balance.low 预警；留空表示不启用</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" @click="submitForm">保存</el-button>
      </template>
    </el-dialog>

    <DetailModal v-model="productsVisible" title="参保产品">
      <el-table :data="productsList" size="small">
        <el-table-column prop="insurer" label="保司" />
        <el-table-column prop="product" label="产品" />
        <el-table-column prop="insured_count" label="在保人数" />
        <el-table-column label="保费">
          <template #default="{ row }">{{ money(row.premium_total) }}</template>
        </el-table-column>
      </el-table>
    </DetailModal>

    <el-dialog v-model="workUnitsVisible" :title="`实际用工单位管理 · ${workUnitsTarget?.name ?? ''}`" width="960px" destroy-on-close>
      <WorkUnitsPanel v-if="workUnitsTarget" :enterprise-id="workUnitsTarget.id" />
    </el-dialog>

    <el-dialog v-model="openApiVisible" :title="`开放平台密钥 · ${openApiTarget?.name ?? ''}`" width="960px" destroy-on-close>
      <OpenApiClientsPanel v-if="openApiTarget" :enterprise-id="openApiTarget.id" />
    </el-dialog>
  </div>
</template>

<style scoped>
.pricing-error {
  display: block;
  color: var(--el-color-danger);
  line-height: 1.3;
}

.enterprises-panel {
  display: grid;
  gap: 18px;
}
.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 14px;
}
.filter-row {
  padding: 0 20px 14px;
}
.muted {
  color: var(--el-text-color-placeholder);
  font-size: 12px;
}
.op-more {
  margin-left: 12px;
  vertical-align: middle;
}
.hint {
  display: block;
  color: var(--el-text-color-placeholder);
  font-size: 11px;
  margin-top: 4px;
}
</style>
