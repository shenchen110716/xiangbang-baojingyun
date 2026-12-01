<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as positionsApi from '@/api/positions'
import { listPlans, openPlanImage } from '@/api/plans'
import { createInsured } from '@/api/insured'
import type { ActualEmployer, InsurancePlan, PositionVideo, WorkPosition } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import PageCard from '@/components/PageCard.vue'
import FilterBar from '@/components/FilterBar.vue'
import StatTile from '@/components/StatTile.vue'
import DetailModal from '@/components/DetailModal.vue'
import TablePagination from '@/components/TablePagination.vue'
import { usePagedList } from '@/composables/usePagedList'
import { formatDateTime } from '@/utils/format'
import { isValidIdNumber } from '@/utils/idNumber'
import { OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS, type OccupationClass } from '@/utils/occupation'
import WorkUnitsPanel from '@/views/enterprises/WorkUnitsPanel.vue'

const auth = useAuthStore()
const isEnterprise = computed(() => auth.isEnterprise())

const loading = ref(true)
const list = ref<WorkPosition[]>([])
const employers = ref<ActualEmployer[]>([])
const plans = ref<InsurancePlan[]>([])
const search = ref('')
const employerFilter = ref<number | null>(null)
const classFilter = ref('')
const workUnitsVisible = ref(false)

async function load() {
  loading.value = true
  try {
    const [positions, employerList, planList] = await Promise.all([
      positionsApi.listPositions(),
      positionsApi.listActualEmployers(),
      listPlans(),
    ])
    list.value = positions
    employers.value = employerList
    plans.value = planList
  } finally {
    loading.value = false
  }
}
onMounted(load)

const filtered = computed(() => {
  let rows = list.value
  if (search.value) {
    const q = search.value.toLowerCase()
    rows = rows.filter((x) => [x.name, x.actual_employer_name || x.actual_employer, x.occupation_class].some((v) => (v || '').toLowerCase().includes(q)))
  }
  if (employerFilter.value) rows = rows.filter((x) => x.actual_employer_id === employerFilter.value)
  if (classFilter.value) rows = rows.filter((x) => x.occupation_class === classFilter.value)
  return rows
})
const { page, pageSize, total: pagedTotal, paged } = usePagedList(filtered)
const pendingCount = computed(() => list.value.filter((x) => x.status === 'pending').length)
const approvedCount = computed(() => list.value.filter((x) => x.status === 'approved').length)

function statusLabel(item: WorkPosition) {
  if (item.status === 'approved') return { text: '已定类', type: 'success' }
  if (item.status === 'rejected') return { text: '审核驳回', type: 'danger' }
  if (item.status === 'supplement') return { text: '待补充材料', type: 'warning' }
  return { text: item.video_count ? '待平台定类' : '待上传视频', type: 'info' }
}

const activeEmployers = computed(() => employers.value.filter((x) => x.status === 'active'))

// ---- create/edit + video upload (enterprise) ----
const formVisible = ref(false)
const editingId = ref<number | null>(null)
const form = reactive({ actual_employer_id: null as number | null, name: '', plan_id: null as number | null })
const selectedPlanHasImage = computed(() => !!form.plan_id && !!plans.value.find((p) => p.id === form.plan_id)?.has_image)
const videoFile = ref<File | null>(null)
const uploading = ref(false)

function openCreate() {
  editingId.value = null
  Object.assign(form, { actual_employer_id: null, name: '', plan_id: null })
  videoFile.value = null
  formVisible.value = true
}
function openEdit(item: WorkPosition) {
  editingId.value = item.id
  Object.assign(form, { actual_employer_id: item.actual_employer_id, name: item.name, plan_id: item.plan_id ?? null })
  videoFile.value = null
  formVisible.value = true
}
function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  videoFile.value = input.files?.[0] || null
}
async function submitForm() {
  if (!form.actual_employer_id || !form.name) { ElMessage.error('请选择实际工作单位并填写岗位名称'); return }
  if (!editingId.value && !videoFile.value) { ElMessage.error('新增岗位必须上传岗位视频'); return }
  const employer = employers.value.find((x) => x.id === form.actual_employer_id)
  // 企业端可以直接选定意向保司产品；plan_id 要跟着表单一起提交，不然编辑时
  // 只改了名字，之前选的产品也会被后端当成"没传"处理而清空。
  const payload = { actual_employer_id: form.actual_employer_id, actual_employer: employer?.name || '', name: form.name, plan_id: isEnterprise.value ? form.plan_id : undefined }
  uploading.value = true
  try {
    let id = editingId.value
    if (id) await positionsApi.updatePosition(id, payload)
    else {
      const created = await positionsApi.createPosition(payload)
      id = created.id
    }
    if (videoFile.value && id) await positionsApi.uploadPositionVideo(id, videoFile.value)
    ElMessage.success('保存成功')
    formVisible.value = false
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    uploading.value = false
  }
}

async function removePosition(item: WorkPosition) {
  try {
    await ElMessageBox.confirm(`确定删除岗位「${item.name}」吗？`, '删除确认', { type: 'warning' })
  } catch { return }
  try {
    await positionsApi.deletePosition(item.id)
    ElMessage.success('已删除')
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

// ---- video viewer ----
const videosVisible = ref(false)
const videosList = ref<PositionVideo[]>([])
const videosTargetId = ref<number | null>(null)
const deletingVideoId = ref<number | null>(null)
async function openVideos(item: WorkPosition) {
  videosVisible.value = true
  videosTargetId.value = item.id
  videosList.value = await positionsApi.listPositionVideos(item.id)
}
async function removeVideo(video: PositionVideo) {
  try {
    await ElMessageBox.confirm('删除后视频文件不可恢复，确认删除该无效视频？', '删除视频', { type: 'warning' })
  } catch {
    return
  }
  try {
    deletingVideoId.value = video.id
    await positionsApi.deletePositionVideo(video.id)
    ElMessage.success('已删除')
    if (videosTargetId.value) videosList.value = await positionsApi.listPositionVideos(videosTargetId.value)
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    deletingVideoId.value = null
  }
}

// ---- review (admin) ----
const reviewVisible = ref(false)
const reviewTarget = ref<WorkPosition | null>(null)
// 默认空：审核人必须自己选一次。旧默认值是一个压根不存在的等级，不动下拉直接
// 提交会被后端 422 拒掉（看起来像系统坏了），选中它提交则静默按基准价定价。
const reviewForm = reactive({ status: 'approved' as 'approved' | 'rejected' | 'supplement', occupation_class: '' as '' | OccupationClass, plan_id: null as number | null, review_note: '' })
function openReview(item: WorkPosition) {
  reviewTarget.value = item
  const current = item.occupation_class
  Object.assign(reviewForm, { status: 'approved', occupation_class: current && current !== PENDING_OCCUPATION_CLASS ? current : '', plan_id: item.plan_id, review_note: '' })
  reviewVisible.value = true
}
async function submitReview() {
  if (!reviewTarget.value) return
  if (reviewForm.status === 'approved' && !reviewTarget.value.video_count) { ElMessage.error('岗位视频上传后才能审核通过'); return }
  if (reviewForm.status === 'approved' && !reviewForm.occupation_class) { ElMessage.error('请选择职业类别'); return }
  if (reviewForm.status !== 'approved' && !reviewForm.review_note) { ElMessage.error('补件或驳回时必须填写审核意见'); return }
  try {
    await positionsApi.reviewPosition(reviewTarget.value.id, {
      status: reviewForm.status,
      occupation_class: reviewForm.status === 'approved' ? reviewForm.occupation_class : undefined,
      plan_id: reviewForm.status === 'approved' ? reviewForm.plan_id : null,
      review_note: reviewForm.review_note,
    })
    ElMessage.success('审核完成')
    reviewVisible.value = false
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

// ---- 立即投保（已定类岗位）：投保单位/实际用工单位/岗位都已经从这一行知道，
// 企业端只需要填姓名+身份证号，减少重复选择；第一人成功后可以连续投保下一人 ----
const quickInsureVisible = ref(false)
const quickInsurePosition = ref<WorkPosition | null>(null)
const quickInsureForm = reactive({ name: '', id_number: '' })
const quickInsureSaving = ref(false)
const quickInsureLocked = ref(false)
const quickInsureCount = ref(0)
const quickInsureIdInvalid = computed(() => !!quickInsureForm.id_number && !isValidIdNumber(quickInsureForm.id_number))

function openQuickInsure(item: WorkPosition) {
  quickInsurePosition.value = item
  Object.assign(quickInsureForm, { name: '', id_number: '' })
  quickInsureLocked.value = false
  quickInsureCount.value = 0
  quickInsureVisible.value = true
}
async function submitQuickInsure() {
  const position = quickInsurePosition.value
  if (!position) return
  if (!quickInsureForm.name.trim() || !quickInsureForm.id_number.trim()) { ElMessage.error('请填写姓名和身份证号'); return }
  if (quickInsureIdInvalid.value) { ElMessage.error('身份证号校验位不正确，请核对后再提交'); return }
  quickInsureSaving.value = true
  try {
    await createInsured({
      enterprise_id: position.enterprise_id,
      position_id: position.id,
      name: quickInsureForm.name.trim(),
      id_number: quickInsureForm.id_number.trim(),
    })
    quickInsureCount.value += 1
    quickInsureLocked.value = true
    ElMessage.success(`已投保第 ${quickInsureCount.value} 人`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    quickInsureSaving.value = false
  }
}
function continueQuickInsure() {
  Object.assign(quickInsureForm, { name: '', id_number: '' })
  quickInsureLocked.value = false
}
function finishQuickInsure() {
  quickInsureVisible.value = false
  load()
}
</script>

<template>
  <div v-loading="loading" class="positions-view">
    <div class="stat-grid">
      <StatTile label="岗位总数" :value="list.length" />
      <StatTile label="待定类" :value="pendingCount" hint-type="warning" />
      <StatTile label="已定类" :value="approvedCount" hint-type="success" />
    </div>

    <PageCard :title="isEnterprise ? '岗位参保方案' : '岗位审核与定类'" :count="filtered.length">
      <template #actions>
        <el-button v-if="isEnterprise" @click="workUnitsVisible = true">实际用工单位管理</el-button>
        <el-button v-if="isEnterprise" type="primary" @click="openCreate">＋ 新增岗位并上传视频</el-button>
      </template>
      <div class="filter-row">
        <FilterBar v-model:search="search" placeholder="按岗位名称/实际用工单位/类别搜索">
          <el-select v-model="employerFilter" placeholder="按参保单位筛选" clearable filterable style="width: 170px">
            <el-option v-for="e in employers" :key="e.id" :label="e.name" :value="e.id" />
          </el-select>
          <el-select v-model="classFilter" placeholder="按类别筛选" clearable style="width: 130px">
            <el-option v-for="c in OCCUPATION_CLASSES" :key="c" :label="c" :value="c" />
          </el-select>
        </FilterBar>
      </div>
      <el-table :data="paged" size="small" max-height="560">
        <el-table-column label="岗位名称" min-width="160">
          <template #default="{ row }">
            <div>{{ row.name }}</div>
            <div><small class="muted">编号 #{{ row.id }}</small></div>
            <small class="muted">{{ row.actual_employer_name || row.actual_employer || '—' }}</small>
          </template>
        </el-table-column>
        <el-table-column label="岗位视频" width="110">
          <template #default="{ row }">
            <el-button v-if="row.video_count" link type="primary" size="small" @click="openVideos(row)">{{ isEnterprise ? '查看' : '管理视频' }}（{{ row.video_count }}）</el-button>
            <span v-else class="muted">未上传</span>
          </template>
        </el-table-column>
        <el-table-column label="职业类别/方案" min-width="150">
          <template #default="{ row }">
            <div>{{ row.occupation_class || '—' }}</div>
            <small class="muted">{{ row.plan_name || '—' }}</small>
          </template>
        </el-table-column>
        <el-table-column label="审核状态/意见" min-width="170">
          <template #default="{ row }">
            <el-tag :type="statusLabel(row).type" size="small">{{ statusLabel(row).text }}</el-tag>
            <div v-if="row.review_note" class="muted note-line" :title="row.review_note">{{ row.review_note }}</div>
          </template>
        </el-table-column>
        <el-table-column label="添加人/时间" width="170">
          <template #default="{ row }">
            <div>{{ row.creator_name || '—' }}</div>
            <small class="muted">{{ formatDateTime(row.created_at) }}</small>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="260" fixed="right">
          <template #default="{ row }">
            <template v-if="isEnterprise">
              <el-button v-if="row.status === 'approved'" type="primary" size="small" @click="openQuickInsure(row)">立即投保</el-button>
              <template v-if="row.has_active_people">
                <span class="muted">已有参保员工，不可编辑/删除</span>
              </template>
              <template v-else>
                <el-button link type="primary" size="small" @click="openEdit(row)">编辑/上传视频</el-button>
                <el-button link type="danger" size="small" @click="removePosition(row)">删除</el-button>
              </template>
            </template>
            <el-button v-else link type="primary" size="small" @click="openReview(row)">审核定类</el-button>
          </template>
        </el-table-column>
      </el-table>
      <TablePagination v-model:page="page" v-model:page-size="pageSize" :total="pagedTotal" />
    </PageCard>

    <el-dialog v-model="formVisible" :title="editingId ? '编辑岗位' : '新增岗位'" width="500px">
      <el-form :model="form" label-width="120px">
        <el-form-item label="实际工作单位" required>
          <el-select v-model="form.actual_employer_id" style="width: 100%" placeholder="请选择">
            <el-option v-for="e in activeEmployers" :key="e.id" :label="e.name" :value="e.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="岗位名称" required><el-input v-model="form.name" /></el-form-item>
        <el-form-item v-if="isEnterprise" label="意向保司产品">
          <el-select v-model="form.plan_id" clearable placeholder="如已有意向可提前选择，也可留空由平台/保司审核时分配" style="width: 100%">
            <el-option v-for="p in plans" :key="p.id" :label="`${p.insurer} · ${p.name}`" :value="p.id" />
          </el-select>
          <div v-if="selectedPlanHasImage" style="margin-top: 6px">
            <el-button link type="primary" size="small" @click="openPlanImage(form.plan_id!)">查看方案图片</el-button>
            <el-button link type="primary" size="small" @click="openPlanImage(form.plan_id!, true)">下载</el-button>
          </div>
        </el-form-item>
        <el-form-item label="岗位视频" :required="!editingId">
          <input type="file" accept="video/mp4,video/quicktime,.m4v" @change="onFileChange" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitForm">保存</el-button>
      </template>
    </el-dialog>

    <DetailModal v-model="videosVisible" title="岗位视频">
      <div v-for="v in videosList" :key="v.id" class="video-item">
        <video :src="v.url" controls style="width: 100%; max-height: 320px" />
        <div class="video-meta">
          <el-tag size="small" :type="v.status === 'approved' ? 'success' : v.status === 'rejected' ? 'danger' : 'info'">
            {{ v.status === 'approved' ? '已审核' : v.status === 'rejected' ? '已驳回' : '等待审核' }}
          </el-tag>
          <span v-if="v.review_note" class="muted">{{ v.review_note }}</span>
          <span class="muted">{{ formatDateTime(v.created_at) }}</span>
          <el-button v-if="!isEnterprise" link type="danger" size="small" :loading="deletingVideoId === v.id" @click="removeVideo(v)">删除无效视频</el-button>
        </div>
      </div>
      <el-empty v-if="!videosList.length" description="暂无视频" />
    </DetailModal>

    <el-dialog v-model="reviewVisible" title="岗位审核定类" width="480px">
      <el-form v-if="reviewTarget" :model="reviewForm" label-width="110px">
        <el-form-item label="岗位">
          <span>{{ reviewTarget.name }} · {{ reviewTarget.actual_employer_name || reviewTarget.actual_employer }}</span>
        </el-form-item>
        <p v-if="!reviewTarget.video_count" class="warning-text">该岗位尚未上传视频，无法审核通过。</p>
        <el-form-item label="审核结果">
          <el-select v-model="reviewForm.status" style="width: 100%">
            <el-option label="审核通过" value="approved" />
            <el-option label="待补充材料" value="supplement" />
            <el-option label="审核驳回" value="rejected" />
          </el-select>
        </el-form-item>
        <el-form-item label="职业类别" :required="reviewForm.status === 'approved'">
          <el-select v-model="reviewForm.occupation_class" :disabled="reviewForm.status !== 'approved'" placeholder="请选择职业类别" style="width: 100%">
            <el-option v-for="c in OCCUPATION_CLASSES" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="关联保险方案">
          <el-select v-model="reviewForm.plan_id" :disabled="reviewForm.status !== 'approved'" clearable placeholder="暂不关联" style="width: 100%">
            <el-option v-for="p in plans" :key="p.id" :label="`${p.insurer} · ${p.name}`" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="审核意见" :required="reviewForm.status !== 'approved'">
          <el-input v-model="reviewForm.review_note" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="reviewVisible = false">取消</el-button>
        <el-button type="primary" @click="submitReview">提交审核</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="workUnitsVisible" title="实际用工单位管理" width="800px" append-to-body destroy-on-close>
      <WorkUnitsPanel />
    </el-dialog>

    <el-dialog v-model="quickInsureVisible" title="立即投保" width="440px" append-to-body destroy-on-close>
      <div v-if="quickInsurePosition" class="locked-banner" style="margin-bottom: 16px">
        <div>{{ quickInsurePosition.actual_employer_name || quickInsurePosition.actual_employer }} · {{ quickInsurePosition.name }}</div>
        <small class="muted">{{ quickInsurePosition.occupation_class }} · {{ quickInsurePosition.plan_name || '未绑定保险方案' }}</small>
      </div>
      <div v-if="quickInsureLocked" class="locked-banner" style="margin-bottom: 16px">
        <span class="muted">本次已投保 {{ quickInsureCount }} 人，可继续投保下一人，或点“结束投保”关闭</span>
      </div>
      <el-form v-else :model="quickInsureForm" label-width="100px">
        <el-form-item label="姓名" required><el-input v-model="quickInsureForm.name" placeholder="被保险人姓名" /></el-form-item>
        <el-form-item label="身份证号" required>
          <div style="width: 100%">
            <el-input v-model="quickInsureForm.id_number" placeholder="被保险人身份证号" />
            <div v-if="quickInsureIdInvalid" class="muted" style="color: var(--el-color-danger); font-size: 12px; margin-top: 4px">身份证号校验位不正确，请核对</div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <template v-if="quickInsureLocked">
          <el-button @click="finishQuickInsure">结束投保</el-button>
          <el-button type="primary" @click="continueQuickInsure">继续投保</el-button>
        </template>
        <template v-else>
          <el-button @click="quickInsureVisible = false">取消</el-button>
          <el-button type="primary" :loading="quickInsureSaving" @click="submitQuickInsure">提交投保</el-button>
        </template>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.positions-view {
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
/* 审核意见挤在状态标签下方，超长单行省略，完整内容靠 title 悬浮提示 */
.note-line {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-top: 2px;
}
.locked-banner {
  background: var(--el-fill-color-light);
  border-radius: 6px;
  padding: 10px 14px;
  font-size: 13px;
  color: var(--el-text-color-regular);
}
.video-item {
  margin-bottom: 16px;
}
.video-meta {
  display: flex;
  gap: 10px;
  align-items: center;
  margin-top: 8px;
  font-size: 12px;
}
.warning-text {
  color: var(--el-color-danger);
  font-size: 12px;
  margin: 0 0 12px;
}
</style>
