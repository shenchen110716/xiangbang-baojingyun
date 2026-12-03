<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { INVOICE_STATUS_TEXT } from '@/api/finance'
import { exportInsurerMonthlyPremium, flagInsuredPerson, getInsurerMonthlyPremiumDetail, getInsurerMonthlyPremiumSummary, getInsurerProfile, getInsurerSettlement, listInsurerClaimDocuments, listInsurerClaims, listInsurerInsured, listInsurerInvoices, listInsurerPlans, listInsurerPolicies, listInsurerPositionVideos, listInsurerPositions, reviewInsurerClaim, reviewInsurerPosition, submitInsurerProfileEdit, uploadInsurerInvoiceDocument, uploadInsurerPolicyDocument } from '@/api/insurerPortal'
import type { InsurerMonthlyPremium, InsurerMonthlyPremiumRow, InsurerSettlement } from '@/api/insurerPortal'
import type { Claim, ClaimDocument, Insurer, InsurancePlan, Invoice, InsuredPerson, Policy, PositionVideo, WorkPosition } from '@/api/types'

import { OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS } from '@/utils/occupation'
import PageCard from '@/components/PageCard.vue'
import PasswordChangeDialog from '@/components/PasswordChangeDialog.vue'
import HelpDrawer from '@/components/HelpDrawer.vue'
import TablePagination from '@/components/TablePagination.vue'
import { usePagedList } from '@/composables/usePagedList'
import { matchesMaskedIdNumber } from '@/utils/idNumber'

const STATUS_LABELS: Record<string, string> = { active: '在保', pending: '待生效', stopped: '已停保' }
function statusLabel(status: string) {
  return STATUS_LABELS[status] || status
}

const router = useRouter()
const auth = useAuthStore()

const tab = ref('positions')
const loading = ref(true)
const passwordDialogVisible = ref(false)
const helpVisible = ref(false)

const profile = ref<Insurer | null>(null)
const profileForm = reactive({ name: '', contact: '', phone: '', credit_code: '', email: '', address: '' })
const profileSaving = ref(false)

async function loadProfile() {
  profile.value = await getInsurerProfile()
  if (profile.value) {
    Object.assign(profileForm, { name: profile.value.name, contact: profile.value.contact, phone: profile.value.phone, credit_code: profile.value.credit_code, email: profile.value.email, address: profile.value.address })
  }
}

const positions = ref<WorkPosition[]>([])
async function loadPositions() {
  positions.value = await listInsurerPositions()
}
const positionPlans = ref<InsurancePlan[]>([])
async function loadPositionPlans() {
  positionPlans.value = await listInsurerPlans()
}
const pendingPositions = computed(() => positions.value.filter((x) => x.status !== 'approved'))
const approvedPositions = computed(() => positions.value.filter((x) => x.status === 'approved'))
const { page: pendingPositionsPage, pageSize: pendingPositionsPageSize, total: pendingPositionsTotal, paged: pendingPositionsPaged } = usePagedList(pendingPositions)
const { page: approvedPositionsPage, pageSize: approvedPositionsPageSize, total: approvedPositionsTotal, paged: approvedPositionsPaged } = usePagedList(approvedPositions)

const positionVideosVisible = ref(false)
const positionVideosTarget = ref<WorkPosition | null>(null)
const positionVideos = ref<PositionVideo[]>([])
const positionVideosLoading = ref(false)
async function openPositionVideos(row: WorkPosition) {
  positionVideosTarget.value = row
  positionVideosVisible.value = true
  positionVideosLoading.value = true
  try {
    const result = await listInsurerPositionVideos(row.id)
    if (positionVideosTarget.value?.id === row.id) positionVideos.value = result
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    if (positionVideosTarget.value?.id === row.id) positionVideosLoading.value = false
  }
}

// 和 miniprogram/pages/claims/claims.js 的 maskId() 保持一致的脱敏规则。
function maskId(value: string) {
  const text = String(value || '')
  return text.length > 10 ? `${text.slice(0, 3)}${'*'.repeat(text.length - 7)}${text.slice(-4)}` : text
}

const policies = ref<Policy[]>([])
async function loadPolicies() {
  policies.value = await listInsurerPolicies()
}
const { page: policiesPage, pageSize: policiesPageSize, total: policiesTotal, paged: policiesPaged } = usePagedList(policies)

async function handlePolicyUpload(policyId: number, file: File) {
  try {
    await uploadInsurerPolicyDocument(policyId, file)
    ElMessage.success('保单文件已上传')
    loadPolicies()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

const settlement = ref<InsurerSettlement | null>(null)
async function loadSettlement() {
  settlement.value = await getInsurerSettlement()
}
const settlementRows = computed(() => settlement.value?.rows || [])
const { page: settlementRowsPage, pageSize: settlementRowsPageSize, total: settlementRowsTotal, paged: settlementRowsPaged } = usePagedList(settlementRows)

const monthlyPremium = ref<InsurerMonthlyPremium[]>([])
async function loadMonthlyPremium() {
  monthlyPremium.value = await getInsurerMonthlyPremiumSummary()
}
const { page: monthlyPage, pageSize: monthlyPageSize, total: monthlyTotal, paged: monthlyPaged } = usePagedList(monthlyPremium)

const monthlyDetailVisible = ref(false)
const monthlyDetailMonth = ref('')
const monthlyDetailRows = ref<InsurerMonthlyPremiumRow[]>([])
const { page: monthlyDetailPage, pageSize: monthlyDetailPageSize, total: monthlyDetailTotal, paged: monthlyDetailPaged } = usePagedList(monthlyDetailRows)
const monthlyDetailLoading = ref(false)
const monthlyDetailExporting = ref(false)
async function openMonthlyDetail(row: InsurerMonthlyPremium) {
  monthlyDetailMonth.value = row.month
  monthlyDetailVisible.value = true
  monthlyDetailLoading.value = true
  try {
    const result = await getInsurerMonthlyPremiumDetail(row.month)
    if (monthlyDetailMonth.value === row.month) monthlyDetailRows.value = result
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    if (monthlyDetailMonth.value === row.month) monthlyDetailLoading.value = false
  }
}
async function exportMonthlyDetail() {
  if (!monthlyDetailMonth.value) return
  monthlyDetailExporting.value = true
  try {
    const blob = await exportInsurerMonthlyPremium(monthlyDetailMonth.value)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `premium-${monthlyDetailMonth.value}.xlsx`
    link.click()
    URL.revokeObjectURL(url)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    monthlyDetailExporting.value = false
  }
}

const invoices = ref<Invoice[]>([])
async function loadInvoices() {
  invoices.value = await listInsurerInvoices()
}
const { page: invoicesPage, pageSize: invoicesPageSize, total: invoicesTotal, paged: invoicesPaged } = usePagedList(invoices)

// 保司端上传发票文件（用户反馈 2026-07-29：用户端申请、保司/平台端上传、
// 用户端下载）。
async function handleInvoiceUpload(invoiceId: number, file: File) {
  try {
    await uploadInsurerInvoiceDocument(invoiceId, file)
    ElMessage.success('发票文件已上传')
    loadInvoices()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

const insuredList = ref<InsuredPerson[]>([])
async function loadInsured() {
  insuredList.value = await listInsurerInsured()
}
const insuredSearch = ref('')
const filteredInsuredList = computed(() => {
  const q = insuredSearch.value.trim()
  if (!q) return insuredList.value
  // 保司核保视图拿到的身份证号一律是打码的（backend/routers/insurer_portal.py:106），
  // 所以这里不是"部分用户搜不到"，是每个保司账号整号搜索都搜不到
  return insuredList.value.filter((x) => x.name.includes(q) || matchesMaskedIdNumber(x.id_number || '', q))
})
const { page: insuredPage, pageSize: insuredPageSize, total: insuredTotal, paged: insuredPaged } = usePagedList(filteredInsuredList)

const flagDialogVisible = ref(false)
const flagTarget = ref<InsuredPerson | null>(null)
const flagReason = ref('')
function openFlagDialog(row: InsuredPerson) {
  flagTarget.value = row
  flagReason.value = row.insurer_flag_reason || ''
  flagDialogVisible.value = true
}
async function submitFlag() {
  if (!flagTarget.value) return
  try {
    await flagInsuredPerson(flagTarget.value.id, flagReason.value)
    ElMessage.success(flagReason.value ? '已标注' : '已取消标注')
    flagDialogVisible.value = false
    loadInsured()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

const claims = ref<Claim[]>([])
async function loadClaims() {
  claims.value = await listInsurerClaims()
}
const { page: claimsPage, pageSize: claimsPageSize, total: claimsTotal, paged: claimsPaged } = usePagedList(claims)

const claimDialogVisible = ref(false)
const claimTarget = ref<Claim | null>(null)
const claimDocuments = ref<ClaimDocument[]>([])
const claimDocumentsLoading = ref(false)
const claimForm = reactive({ status: 'approved' as 'approved' | 'rejected' | 'supplement', approved_amount: 0, rejection_reason: '', note: '' })
async function openClaimDialog(row: Claim) {
  claimTarget.value = row
  Object.assign(claimForm, { status: 'approved', approved_amount: 0, rejection_reason: '', note: '' })
  claimDialogVisible.value = true
  claimDocumentsLoading.value = true
  try {
    const result = await listInsurerClaimDocuments(row.id)
    if (claimTarget.value?.id === row.id) claimDocuments.value = result
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    if (claimTarget.value?.id === row.id) claimDocumentsLoading.value = false
  }
}
async function submitClaimReview() {
  if (!claimTarget.value) return
  if (claimForm.status === 'approved' && claimForm.approved_amount <= 0) { ElMessage.error('核赔通过需登记核赔金额'); return }
  if (claimForm.status === 'rejected' && !claimForm.rejection_reason.trim()) { ElMessage.error('拒赔需填写原因'); return }
  try {
    await reviewInsurerClaim(claimTarget.value.id, claimForm)
    ElMessage.success('已提交')
    claimDialogVisible.value = false
    loadClaims()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function load() {
  loading.value = true
  try {
    if (!auth.user) await auth.loadProfile()
    if (auth.user?.role !== 'insurer') {
      router.replace({ name: 'home' })
      return
    }
    await loadProfile()
    await loadPositions()
    await loadPositionPlans()
    await loadPolicies()
    await loadSettlement()
    await loadMonthlyPremium()
    await loadInvoices()
    await loadInsured()
    await loadClaims()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    loading.value = false
  }
}
onMounted(load)

async function submitProfileEdit() {
  if (!profileForm.name.trim()) { ElMessage.error('请填写保险公司名称'); return }
  profileSaving.value = true
  try {
    profile.value = await submitInsurerProfileEdit(profileForm)
    ElMessage.success('已提交，等待平台审核后生效')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    profileSaving.value = false
  }
}

// 岗位核保：待审核岗位既包含已经分派到本保司方案下的岗位，也包含尚未被任何
// 一方认领的岗位（plan_id 为空）——后者的 occupation_class/plan_id 都还没有
// 值，不能直接拿 row 上的旧值去调审核接口（那样职业类别会传"待定"、方案会
// 传空，后端会 400/403），必须弹窗让保司选定类别 + 从自己名下的方案里选一个。
const positionReviewVisible = ref(false)
const positionReviewTarget = ref<WorkPosition | null>(null)
const positionReviewForm = reactive({ status: 'approved' as 'approved' | 'rejected' | 'supplement', occupation_class: '', plan_id: null as number | null, review_note: '' })
const positionReviewSaving = ref(false)
function openPositionReview(row: WorkPosition) {
  positionReviewTarget.value = row
  Object.assign(positionReviewForm, {
    status: 'approved',
    occupation_class: row.occupation_class && row.occupation_class !== PENDING_OCCUPATION_CLASS ? row.occupation_class : '',
    plan_id: row.plan_id ?? null,
    review_note: '',
  })
  positionReviewVisible.value = true
}
async function submitPositionReview() {
  if (!positionReviewTarget.value) return
  if (!positionReviewTarget.value.video_count) { ElMessage.error('岗位视频上传后才能审核'); return }
  if (positionReviewForm.status === 'approved' && !positionReviewForm.occupation_class) { ElMessage.error('请选择职业类别'); return }
  if (positionReviewForm.status !== 'approved' && !positionReviewForm.review_note.trim()) { ElMessage.error('补件或驳回时必须填写审核意见'); return }
  if (!positionReviewForm.plan_id) { ElMessage.error('请选择要分派到的保险方案'); return }
  positionReviewSaving.value = true
  try {
    await reviewInsurerPosition(positionReviewTarget.value.id, {
      status: positionReviewForm.status,
      occupation_class: positionReviewForm.status === 'approved' ? positionReviewForm.occupation_class : undefined,
      plan_id: positionReviewForm.plan_id,
      review_note: positionReviewForm.review_note,
    })
    ElMessage.success('审核完成')
    positionReviewVisible.value = false
    loadPositions()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    positionReviewSaving.value = false
  }
}

function logout() {
  ElMessageBox.confirm('确定要退出登录吗？', '退出登录', { type: 'warning' }).then(() => {
    auth.logout()
    router.replace({ name: 'login' })
  })
}
</script>

<template>
  <div class="insurer-portal">
    <header class="portal-header">
      <div class="portal-brand">响帮帮无忧保 · 保司工作台</div>
      <div class="portal-actions">
        <span class="portal-user">{{ auth.user?.name }}</span>
        <el-button size="small" :icon="'QuestionFilled'" @click="helpVisible = true">帮助</el-button>
        <el-button size="small" @click="passwordDialogVisible = true">修改密码</el-button>
        <el-button size="small" @click="logout">退出登录</el-button>
      </div>
    </header>

    <main class="portal-body" v-loading="loading">
      <el-tabs v-model="tab">
        <el-tab-pane label="岗位核保" name="positions">
          <PageCard title="待审核岗位" :count="pendingPositionsTotal" hint="包含已分派到本保司产品线下、以及尚未被任何一方认领的待审核岗位——谁先审核谁认领">
            <el-table :data="pendingPositionsPaged" size="small">
              <el-table-column label="岗位名称" min-width="180">
                <template #default="{ row }">
                  <div>{{ row.name }}</div>
                  <div class="muted">{{ row.actual_employer_name || '—' }}</div>
                </template>
              </el-table-column>
              <el-table-column prop="occupation_class" label="职业类别" width="100" />
              <el-table-column label="岗位视频" width="100">
                <template #default="{ row }">
                  <el-tag v-if="row.video_count" size="small" :type="row.latest_video_status === 'approved' ? 'success' : 'info'">{{ row.video_count }} 段</el-tag>
                  <span v-else class="muted">未上传</span>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="90"><template #default="{ row }"><el-tag size="small" type="info">{{ row.status }}</el-tag></template></el-table-column>
              <el-table-column label="操作" width="160">
                <template #default="{ row }">
                  <el-button link type="primary" size="small" @click="openPositionVideos(row)">查看视频</el-button>
                  <el-button link type="primary" size="small" @click="openPositionReview(row)">审核</el-button>
                </template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!pendingPositionsTotal" description="暂无待审核岗位" :image-size="60" />
            <TablePagination v-if="pendingPositionsTotal" v-model:page="pendingPositionsPage" v-model:page-size="pendingPositionsPageSize" :total="pendingPositionsTotal" />
          </PageCard>

          <PageCard title="已审核岗位" :count="approvedPositionsTotal" hint="仅显示已分派到本保司产品线下、已核保通过的岗位">
            <el-table :data="approvedPositionsPaged" size="small">
              <el-table-column label="岗位名称" min-width="180">
                <template #default="{ row }">
                  <div>{{ row.name }}</div>
                  <div class="muted">{{ row.actual_employer_name || '—' }}</div>
                </template>
              </el-table-column>
              <el-table-column prop="occupation_class" label="职业类别" width="100" />
              <el-table-column label="岗位视频" width="100">
                <template #default="{ row }">
                  <el-tag v-if="row.video_count" size="small" :type="row.latest_video_status === 'approved' ? 'success' : 'info'">{{ row.video_count }} 段</el-tag>
                  <span v-else class="muted">未上传</span>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="90"><template #default><el-tag size="small" type="success">已核保</el-tag></template></el-table-column>
              <el-table-column label="操作" width="120">
                <template #default="{ row }"><el-button link type="primary" size="small" @click="openPositionVideos(row)">查看视频</el-button></template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!approvedPositionsTotal" description="暂无已审核岗位" :image-size="60" />
            <TablePagination v-if="approvedPositionsTotal" v-model:page="approvedPositionsPage" v-model:page-size="approvedPositionsPageSize" :total="approvedPositionsTotal" />
          </PageCard>
        </el-tab-pane>

        <el-tab-pane label="参保管理" name="enrollment">
          <PageCard title="参保员工" :count="insuredTotal" hint="只能标注异常原因，不能直接修改参保状态">
            <template #actions>
              <el-input v-model="insuredSearch" placeholder="按姓名/身份证号搜索" clearable style="width: 220px" />
            </template>
            <el-table :data="insuredPaged" size="small">
              <el-table-column label="被保险人" min-width="170">
                <template #default="{ row }">
                  <div>{{ row.name }}</div>
                  <div class="muted">{{ maskId(row.id_number) }}</div>
                </template>
              </el-table-column>
              <el-table-column label="参保/停保时间" width="150">
                <template #default="{ row }">
                  <div>参保 {{ row.effective_at ? row.effective_at.slice(0, 10) : '—' }}</div>
                  <div class="muted">停保 {{ row.terminated_at ? row.terminated_at.slice(0, 10) : '—' }}</div>
                </template>
              </el-table-column>
              <el-table-column label="状态/异常标注" min-width="160">
                <template #default="{ row }">
                  <div>{{ statusLabel(row.status) }}</div>
                  <!-- 标注原因可能很长，tag 内单行省略，完整内容靠 title 悬浮 -->
                  <div v-if="row.insurer_flag_reason" class="flag-line" :title="row.insurer_flag_reason">
                    <el-tag type="danger" size="small">{{ row.insurer_flag_reason }}</el-tag>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="100">
                <template #default="{ row }"><el-button link type="primary" size="small" @click="openFlagDialog(row)">标注</el-button></template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!insuredTotal" :description="insuredSearch ? '没有匹配的员工' : '暂无名下参保员工'" :image-size="60" />
            <TablePagination v-if="insuredTotal" v-model:page="insuredPage" v-model:page-size="insuredPageSize" :total="insuredTotal" />
          </PageCard>

          <PageCard title="名下保单" :count="policiesTotal">
            <el-table :data="policiesPaged" size="small">
              <el-table-column prop="policy_no" label="保单号" min-width="160" />
              <el-table-column label="保费" width="100"><template #default="{ row }">{{ row.premium }}</template></el-table-column>
              <el-table-column label="保单文件" min-width="160">
                <template #default="{ row }">
                  <a v-if="row.document_download_url" :href="row.document_download_url" target="_blank">{{ row.document_name || '查看文件' }}</a>
                  <span v-else class="muted">未上传</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="140">
                <template #default="{ row }">
                  <el-upload :show-file-list="false" :auto-upload="false" accept=".pdf,.jpg,.jpeg,.png"
                             @change="(f: { raw: File }) => handlePolicyUpload(row.id, f.raw)">
                    <el-button link type="primary" size="small">{{ row.document_download_url ? '重新上传' : '上传' }}</el-button>
                  </el-upload>
                </template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!policiesTotal" description="暂无名下保单" :image-size="60" />
            <TablePagination v-if="policiesTotal" v-model:page="policiesPage" v-model:page-size="policiesPageSize" :total="policiesTotal" />
          </PageCard>
        </el-tab-pane>

        <el-tab-pane label="理赔管理" name="claims">
          <PageCard title="名下理赔案件" :count="claimsTotal" hint="只展示已流转到保司审核中或之后节点的案件">
            <el-table :data="claimsPaged" size="small">
              <el-table-column prop="claim_no" label="案件号" min-width="160" />
              <el-table-column prop="person_name" label="被保险人" width="100" />
              <el-table-column prop="enterprise_name" label="投保单位" min-width="140" />
              <el-table-column prop="status" label="状态" width="110" />
              <el-table-column label="操作" width="100">
                <template #default="{ row }">
                  <el-button link type="primary" size="small" @click="openClaimDialog(row)">{{ row.status === 'insurer_review' ? '审核' : '查看' }}</el-button>
                </template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!claimsTotal" description="暂无名下理赔案件" :image-size="60" />
            <TablePagination v-if="claimsTotal" v-model:page="claimsPage" v-model:page-size="claimsPageSize" :total="claimsTotal" />
          </PageCard>
        </el-tab-pane>

        <el-tab-pane label="财务管理" name="settlement">
          <PageCard title="保费结算总览" hint="累计口径——从每个人各自的生效日起累计到今天，已停保的人在停保前的在保期依然计入；仅显示保费与结算价，平台内部利润/返佣数据不对保司开放">
            <div class="stat-grid">
              <div class="stat-tile">
                <div class="stat-label">累计保费合计</div>
                <div class="stat-value">{{ settlement?.total_cumulative_premium ?? '—' }}</div>
              </div>
            </div>
          </PageCard>

          <PageCard title="按月营收总保费" :count="monthlyTotal" hint="按人按天/按月折算，单价为结算价，只列保费大于 0 的月份；点击某月查看明细并可导出">
            <el-table :data="monthlyPaged" size="small">
              <el-table-column prop="month" label="月份" width="120" />
              <el-table-column label="当月保费合计" width="140"><template #default="{ row }">{{ row.total_premium }}</template></el-table-column>
              <el-table-column label="在保人数" width="100"><template #default="{ row }">{{ row.insured_count }}</template></el-table-column>
              <el-table-column label="结算状态" width="170">
                <template #default="{ row }">
                  <el-tag size="small" :type="row.settled ? 'success' : 'info'">{{ row.settled ? '已结算' : '未结算' }}</el-tag>
                  <div class="muted">{{ row.settled_at ? row.settled_at.replace('T', ' ').slice(0, 19) : '—' }}</div>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="100">
                <template #default="{ row }"><el-button link type="primary" size="small" @click="openMonthlyDetail(row)">查看明细</el-button></template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!monthlyTotal" description="暂无按月保费数据" :image-size="60" />
            <TablePagination v-if="monthlyTotal" v-model:page="monthlyPage" v-model:page-size="monthlyPageSize" :total="monthlyTotal" />
          </PageCard>

          <PageCard title="保单结算明细" :count="settlementRowsTotal">
            <el-table :data="settlementRowsPaged" size="small">
              <el-table-column prop="enterprise_name" label="投保单位" min-width="140" />
              <el-table-column label="产品方案/保单号" min-width="160">
                <template #default="{ row }">
                  <div>{{ row.plan_name }}</div>
                  <div class="muted">{{ row.policy_no || '—' }}</div>
                </template>
              </el-table-column>
              <el-table-column label="累计参保人数" width="100"><template #default="{ row }">{{ row.insured_count }}</template></el-table-column>
              <el-table-column label="结算价（单价）" width="120"><template #default="{ row }">{{ row.policy_floor_price ?? '—' }}</template></el-table-column>
              <el-table-column label="累计保费" width="100"><template #default="{ row }">{{ row.premium }}</template></el-table-column>
              <el-table-column prop="status" label="状态" width="90" />
            </el-table>
            <el-empty v-if="!settlementRowsTotal" description="暂无结算数据" :image-size="60" />
            <TablePagination v-if="settlementRowsTotal" v-model:page="settlementRowsPage" v-model:page-size="settlementRowsPageSize" :total="settlementRowsTotal" />
          </PageCard>
        </el-tab-pane>

        <el-tab-pane label="发票管理" name="invoices">
          <PageCard title="名下投保单位发票申请" :count="invoicesTotal">
            <el-table :data="invoicesPaged" size="small">
              <el-table-column prop="enterprise_name" label="投保单位" min-width="140" />
              <el-table-column label="发票抬头 / 税号" min-width="180">
                <template #default="{ row }">
                  <div>{{ row.title }}</div>
                  <div class="muted">{{ row.tax_no || '未填税号' }}</div>
                  <!-- 接收邮箱跟着抬头走：都是开票收件信息，单独一列太浪费 -->
                  <div class="muted">{{ row.email || '未填邮箱' }}</div>
                </template>
              </el-table-column>
              <el-table-column label="票类/费用类型" width="130">
                <template #default="{ row }">
                  <div>{{ row.invoice_type }}</div>
                  <div class="muted">{{ row.account === 'premium' ? '保费' : '使用费' }}</div>
                </template>
              </el-table-column>
              <el-table-column label="金额" width="100"><template #default="{ row }">{{ row.amount }}</template></el-table-column>
              <el-table-column label="状态/发票文件" min-width="150">
                <template #default="{ row }">
                  <div>{{ INVOICE_STATUS_TEXT[row.status] || row.status }}</div>
                  <div class="muted">
                    <a v-if="row.document_download_url" :href="row.document_download_url" target="_blank">{{ row.document_name || '下载' }}</a>
                    <span v-else>未上传</span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="120">
                <template #default="{ row }">
                  <el-upload :show-file-list="false" :auto-upload="false" accept=".pdf,.jpg,.jpeg,.png"
                             @change="(f: { raw: File }) => handleInvoiceUpload(row.id, f.raw)">
                    <el-button link type="primary" size="small">{{ row.document_download_url ? '重新上传' : '上传' }}</el-button>
                  </el-upload>
                </template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!invoicesTotal" description="暂无发票申请" :image-size="60" />
            <TablePagination v-if="invoicesTotal" v-model:page="invoicesPage" v-model:page-size="invoicesPageSize" :total="invoicesTotal" />
          </PageCard>
        </el-tab-pane>

        <el-tab-pane label="基本信息" name="profile">
          <PageCard title="保司基本信息" hint="修改需经平台审核通过后才会生效">
            <el-form :model="profileForm" label-width="120px" style="max-width: 480px; padding: 0 20px 20px">
              <el-form-item label="保险公司名称" required><el-input v-model="profileForm.name" /></el-form-item>
              <el-form-item label="统一社会信用代码"><el-input v-model="profileForm.credit_code" /></el-form-item>
              <el-form-item label="联系人"><el-input v-model="profileForm.contact" /></el-form-item>
              <el-form-item label="联系电话"><el-input v-model="profileForm.phone" /></el-form-item>
              <el-form-item label="邮箱"><el-input v-model="profileForm.email" /></el-form-item>
              <el-form-item label="地址"><el-input v-model="profileForm.address" /></el-form-item>
              <el-form-item>
                <el-button type="primary" :loading="profileSaving" @click="submitProfileEdit">提交变更</el-button>
              </el-form-item>
            </el-form>
            <div v-if="profile?.pending_submitted_at" class="pending-banner">
              有一项变更正在等待平台审核：{{ profile.pending_name || profile.name }} / {{ profile.pending_contact || profile.contact }} / {{ profile.pending_phone || profile.phone }} / {{ profile.pending_credit_code || profile.credit_code }} / {{ profile.pending_email || profile.email }} / {{ profile.pending_address || profile.address }}
            </div>
          </PageCard>
        </el-tab-pane>
      </el-tabs>
    </main>

    <el-dialog v-model="flagDialogVisible" title="标注参停保异常" width="420px">
      <p v-if="flagTarget" class="dialog-subject">{{ flagTarget.name }} · {{ flagTarget.id_number }}</p>
      <el-input v-model="flagReason" type="textarea" :rows="3" placeholder="留空并提交表示取消标注" />
      <template #footer>
        <el-button @click="flagDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="submitFlag">提交</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="claimDialogVisible" :title="claimTarget?.status === 'insurer_review' ? '理赔审核' : '理赔详情'" width="560px">
      <template v-if="claimTarget">
        <div class="claim-detail">
          <p><b>案件号：</b>{{ claimTarget.claim_no }} · <b>状态：</b>{{ claimTarget.status }}</p>
          <p><b>被保险人：</b>{{ claimTarget.person_name }}（{{ maskId(claimTarget.id_number) }}）· <b>投保单位：</b>{{ claimTarget.enterprise_name }}</p>
          <p><b>事故时间/地点：</b>{{ claimTarget.accident_at }} · {{ claimTarget.accident_place }}（{{ claimTarget.accident_type }}）</p>
          <p><b>伤情部位：</b>{{ claimTarget.injury_part || '未填写' }} · <b>就诊医院：</b>{{ claimTarget.hospital || '未填写' }}</p>
          <p><b>诊断：</b>{{ claimTarget.diagnosis || '未填写' }}</p>
          <p><b>事故经过：</b>{{ claimTarget.description || '未填写' }}</p>
          <p><b>医疗费用：</b>{{ claimTarget.medical_cost }} · <b>申请金额：</b>{{ claimTarget.amount }}
            <template v-if="claimTarget.approved_amount"> · <b>核赔金额：</b>{{ claimTarget.approved_amount }}</template>
          </p>
          <p><b>联系人：</b>{{ claimTarget.contact_name || '未填写' }} {{ claimTarget.contact_phone }}</p>
        </div>
        <div v-loading="claimDocumentsLoading" class="claim-documents">
          <p class="claim-documents-title">理赔材料（{{ claimDocuments.length }}）</p>
          <ul v-if="claimDocuments.length">
            <li v-for="doc in claimDocuments" :key="doc.id">
              <a :href="doc.url" target="_blank">{{ doc.name }}</a>
              <small class="muted">（{{ doc.doc_type }} · {{ doc.status }}）</small>
            </li>
          </ul>
          <el-empty v-else description="暂无上传材料" :image-size="40" />
        </div>
      </template>

      <el-form v-if="claimTarget?.status === 'insurer_review'" :model="claimForm" label-width="100px" class="claim-review-form">
        <el-form-item label="审核结论">
          <el-radio-group v-model="claimForm.status">
            <el-radio-button value="approved">核赔通过</el-radio-button>
            <el-radio-button value="rejected">拒赔</el-radio-button>
            <el-radio-button value="supplement">打回补件</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="claimForm.status === 'approved'" label="核赔金额" required>
          <el-input-number v-model="claimForm.approved_amount" :min="0" :step="100" />
        </el-form-item>
        <el-form-item v-if="claimForm.status === 'rejected'" label="拒赔原因" required>
          <el-input v-model="claimForm.rejection_reason" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="备注"><el-input v-model="claimForm.note" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="claimDialogVisible = false">{{ claimTarget?.status === 'insurer_review' ? '取消' : '关闭' }}</el-button>
        <el-button v-if="claimTarget?.status === 'insurer_review'" type="primary" @click="submitClaimReview">提交</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="positionVideosVisible" :title="`${positionVideosTarget?.name || ''} · 岗位视频`" width="520px">
      <div v-loading="positionVideosLoading">
        <div v-for="video in positionVideos" :key="video.id" class="position-video-item">
          <video :src="video.url" controls preload="metadata" class="position-video-player" />
          <div class="position-video-meta">
            <el-tag size="small" :type="video.status === 'approved' ? 'success' : 'info'">{{ video.status }}</el-tag>
            <span v-if="video.review_note" class="muted">{{ video.review_note }}</span>
          </div>
        </div>
        <el-empty v-if="!positionVideosLoading && !positionVideos.length" description="暂无岗位视频" :image-size="50" />
      </div>
      <template #footer>
        <el-button @click="positionVideosVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="positionReviewVisible" title="岗位审核定类" width="480px">
      <el-form v-if="positionReviewTarget" :model="positionReviewForm" label-width="110px">
        <el-form-item label="岗位">
          <span>{{ positionReviewTarget.name }} · {{ positionReviewTarget.actual_employer_name || positionReviewTarget.actual_employer }}</span>
        </el-form-item>
        <p v-if="!positionReviewTarget.video_count" class="warning-text">该岗位尚未上传视频，无法审核。</p>
        <el-form-item label="审核结果">
          <el-select v-model="positionReviewForm.status" style="width: 100%">
            <el-option label="审核通过" value="approved" />
            <el-option label="待补充材料" value="supplement" />
            <el-option label="审核驳回" value="rejected" />
          </el-select>
        </el-form-item>
        <el-form-item label="职业类别" :required="positionReviewForm.status === 'approved'">
          <el-select v-model="positionReviewForm.occupation_class" :disabled="positionReviewForm.status !== 'approved'" style="width: 100%">
            <el-option v-for="c in OCCUPATION_CLASSES" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="分派到方案" required>
          <el-select v-model="positionReviewForm.plan_id" placeholder="请选择本公司名下的方案" style="width: 100%">
            <el-option v-for="p in positionPlans" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="审核意见" :required="positionReviewForm.status !== 'approved'">
          <el-input v-model="positionReviewForm.review_note" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="positionReviewVisible = false">取消</el-button>
        <el-button type="primary" :loading="positionReviewSaving" @click="submitPositionReview">提交审核</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="monthlyDetailVisible" :title="`${monthlyDetailMonth} 保费明细`" width="760px">
      <el-table v-loading="monthlyDetailLoading" :data="monthlyDetailPaged" size="small">
        <el-table-column label="被保险人" min-width="160">
          <template #default="{ row }">
            <div>{{ row.person_name }}</div>
            <div class="muted">{{ maskId(row.id_number) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="投保单位/保单号" min-width="150">
          <template #default="{ row }">
            <div>{{ row.enterprise_name }}</div>
            <div class="muted">{{ row.policy_no || '—' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="参保/停保时间" width="150">
          <template #default="{ row }">
            <div>参保 {{ row.effective_at }}</div>
            <div class="muted">停保 {{ row.terminated_at || '在保' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="参保天数" width="90"><template #default="{ row }">{{ row.billable_days }}</template></el-table-column>
        <el-table-column label="合计保费" width="100"><template #default="{ row }">{{ row.amount }}</template></el-table-column>
      </el-table>
      <el-empty v-if="!monthlyDetailLoading && !monthlyDetailTotal" description="该月暂无应收保费" :image-size="50" />
      <TablePagination v-if="monthlyDetailTotal" v-model:page="monthlyDetailPage" v-model:page-size="monthlyDetailPageSize" :total="monthlyDetailTotal" />
      <template #footer>
        <el-button @click="monthlyDetailVisible = false">关闭</el-button>
        <el-button type="primary" :loading="monthlyDetailExporting" @click="exportMonthlyDetail">导出明细</el-button>
      </template>
    </el-dialog>

    <PasswordChangeDialog v-model="passwordDialogVisible" />
    <HelpDrawer v-model="helpVisible" role="insurer" />
  </div>
</template>

<style scoped>
.insurer-portal {
  min-height: 100vh;
  background: var(--el-bg-color-page);
}
.portal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px 28px;
  background: #fff;
  border-bottom: 1px solid var(--el-border-color-lighter);
}
.portal-brand {
  font-weight: 700;
  font-size: 15px;
}
.portal-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}
.portal-user {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.portal-body {
  max-width: 1080px;
  margin: 0 auto;
  padding: 24px 28px 40px;
}
.pending-banner {
  margin: 0 20px 20px;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--el-color-warning-light-9);
  color: var(--el-color-warning-dark-2);
  font-size: 13px;
}
.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
  padding: 0 20px 20px;
}
.stat-tile {
  padding: 16px;
  border-radius: 10px;
  background: var(--el-fill-color-light);
}
.stat-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.stat-value {
  font-size: 20px;
  font-weight: 700;
  margin-top: 6px;
}
.muted {
  color: var(--el-text-color-placeholder);
  font-size: 12px;
}
.flag-line {
  margin-top: 2px;
}
/* 标注原因可能很长，tag 内容单行省略，完整文案靠 title 悬浮提示 */
.flag-line :deep(.el-tag) {
  max-width: 100%;
}
.flag-line :deep(.el-tag__content) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dialog-subject {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}
.claim-detail p {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.6;
}
.claim-documents {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--el-border-color-lighter);
}
.claim-documents-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
}
.claim-documents ul {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
}
.claim-documents li {
  margin-bottom: 4px;
}
.claim-review-form {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--el-border-color-lighter);
}
.position-video-item {
  margin-bottom: 16px;
}
.position-video-player {
  width: 100%;
  border-radius: 8px;
  background: #000;
}
.position-video-meta {
  margin-top: 6px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.warning-text {
  color: var(--el-color-danger);
  font-size: 12px;
  margin: 0 0 12px;
}
</style>
