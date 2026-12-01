<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as plansApi from '@/api/plans'
import * as rechargeApi from '@/api/recharge'
import type { InsurancePlan, PlanTier } from '@/api/types'
import type { InsurerAccount, InsurerAccountLink } from '@/api/types'
import { money } from '@/utils/format'
import { OCCUPATION_CLASSES, PLAN_OCCUPATION_RANGE_OPTIONS, type OccupationClass } from '@/utils/occupation'
import PageCard from '@/components/PageCard.vue'
import FilterBar from '@/components/FilterBar.vue'
import DetailModal from '@/components/DetailModal.vue'
import TablePagination from '@/components/TablePagination.vue'
import { usePagedList } from '@/composables/usePagedList'

const loading = ref(true)
const list = ref<InsurancePlan[]>([])
const search = ref('')

async function load() {
  loading.value = true
  try {
    list.value = await plansApi.listPlans()
  } finally {
    loading.value = false
  }
}

const insurerAccounts = ref<InsurerAccount[]>([])
const insurerAccountLinks = ref<InsurerAccountLink[]>([])

async function loadInsurerAccounts() {
  const [accounts, links] = await Promise.all([rechargeApi.listInsurerAccounts(), rechargeApi.listInsurerAccountLinks()])
  insurerAccounts.value = accounts
  insurerAccountLinks.value = links
}

const accountFormVisible = ref(false)
const accountEditingId = ref<number | null>(null)
const accountForm = reactive({ label: '', bank_name: '', account_no: '', account_holder: '' })
function openAccountCreate() {
  accountEditingId.value = null
  Object.assign(accountForm, { label: '', bank_name: '', account_no: '', account_holder: '' })
  accountFormVisible.value = true
}
function openAccountEdit(item: InsurerAccount) {
  accountEditingId.value = item.id
  Object.assign(accountForm, { label: item.label, bank_name: item.bank_name, account_no: item.account_no, account_holder: item.account_holder })
  accountFormVisible.value = true
}
async function submitAccountForm() {
  if (!accountForm.bank_name || !accountForm.account_no || !accountForm.account_holder) { ElMessage.error('请填写开户行、账号、账户名称'); return }
  try {
    if (accountEditingId.value) await rechargeApi.updateInsurerAccount(accountEditingId.value, accountForm)
    else await rechargeApi.createInsurerAccount(accountForm)
    ElMessage.success('保存成功')
    accountFormVisible.value = false
    loadInsurerAccounts()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}
async function toggleAccountStatus(item: InsurerAccount) {
  try {
    await rechargeApi.updateInsurerAccount(item.id, { status: item.status === 'active' ? 'paused' : 'active' })
    ElMessage.success('已更新')
    loadInsurerAccounts()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

const linkFormVisible = ref(false)
const linkForm = reactive({ insurer: '', account_id: null as number | null })
// 平台使用费收款账户复用同一张映射表（免迁移），用固定保留键绑定。
const PLATFORM_USAGE_KEY = '平台使用费'
const linkKind = ref<'premium' | 'usage'>('premium')
// 绑定保司时从保险产品里的保险公司去重下拉选择，避免手填与产品名称不一致（导致保单匹配不上）。
const insurerOptions = computed(() => [...new Set(list.value.map((p) => p.insurer).filter((v): v is string => !!v))])
function onLinkKindChange() {
  linkForm.insurer = linkKind.value === 'usage' ? PLATFORM_USAGE_KEY : ''
}
function openLinkCreate(account: InsurerAccount) {
  linkKind.value = 'premium'
  linkForm.insurer = ''
  linkForm.account_id = account.id
  linkFormVisible.value = true
}
async function submitLinkForm() {
  const insurer = linkKind.value === 'usage' ? PLATFORM_USAGE_KEY : linkForm.insurer.trim()
  if (!insurer || !linkForm.account_id) { ElMessage.error('请填写保司名称'); return }
  try {
    await rechargeApi.createInsurerAccountLink({ insurer, account_id: linkForm.account_id })
    ElMessage.success('绑定成功')
    linkFormVisible.value = false
    loadInsurerAccounts()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}
async function removeLink(link: InsurerAccountLink) {
  try {
    await ElMessageBox.confirm(`确定解绑保司「${link.insurer}」吗？不影响历史余额和流水，只影响之后新提交的充值往哪个账户解析。`, '解绑确认', { type: 'warning' })
  } catch { return }
  try {
    await rechargeApi.deleteInsurerAccountLink(link.id)
    ElMessage.success('已解绑')
    loadInsurerAccounts()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

onMounted(() => { load(); loadInsurerAccounts() })

const filtered = computed(() => {
  if (!search.value) return list.value
  const q = search.value.toLowerCase()
  return list.value.filter((x) => [x.insurer, x.name, x.insurer_email].some((v) => (v || '').toLowerCase().includes(q)))
})
const { page, pageSize, total: pagedTotal, paged } = usePagedList(filtered)

// ---- create/edit ----
const editingId = ref<number | null>(null)
const form = reactive({
  insurer: '', insurer_email: '', name: '', occupation_classes: PLAN_OCCUPATION_RANGE_OPTIONS[0] as string, coverage: '',
  price: 0, commission_rate: 0.18, profit_amount: 0, payment_mode: '企业直投',
  billing_mode: 'monthly' as 'monthly' | 'daily', effective_mode: 'next_day' as 'next_day' | 'immediate',
})
// 方案图片：新增时表单里先暂存文件，方案保存成功拿到 id 后紧接着传；
// 编辑时选了文件也是随「保存修改」一起传，行为一致。
const imageFile = ref<File | null>(null)
const editingHasImage = ref(false)
const imageInput = ref<HTMLInputElement | null>(null)
function onImageChange(e: Event) {
  const file = (e.target as HTMLInputElement).files?.[0] || null
  if (file && file.size > 10 * 1024 * 1024) { ElMessage.error('图片不能超过 10MB'); (e.target as HTMLInputElement).value = ''; return }
  imageFile.value = file
}
function resetForm() {
  editingId.value = null
  imageFile.value = null
  editingHasImage.value = false
  if (imageInput.value) imageInput.value.value = ''
  Object.assign(form, { insurer: '', insurer_email: '', name: '', occupation_classes: PLAN_OCCUPATION_RANGE_OPTIONS[0], coverage: '', price: 0, commission_rate: 0.18, profit_amount: 0, payment_mode: '企业直投', billing_mode: 'monthly', effective_mode: 'next_day' })
}
function editPlan(item: InsurancePlan) {
  editingId.value = item.id
  imageFile.value = null
  editingHasImage.value = item.has_image
  if (imageInput.value) imageInput.value.value = ''
  Object.assign(form, {
    insurer: item.insurer, insurer_email: item.insurer_email, name: item.name, occupation_classes: item.occupation_classes,
    coverage: item.coverage, price: item.price, commission_rate: item.commission_rate, profit_amount: item.profit_amount,
    payment_mode: item.payment_mode, billing_mode: item.billing_mode, effective_mode: item.effective_mode,
  })
  window.scrollTo({ top: 0, behavior: 'smooth' })
}
async function removeImage() {
  if (!editingId.value) return
  try {
    await ElMessageBox.confirm('删除后投保单位和HR端将看不到方案图片。确定删除？', '删除方案图片', { type: 'warning' })
  } catch { return }
  try {
    await plansApi.deletePlanImage(editingId.value)
    editingHasImage.value = false
    ElMessage.success('方案图片已删除')
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}
const saving = ref(false)
async function submitForm() {
  if (!form.insurer || !form.name || !form.coverage) { ElMessage.error('请填写保险公司、方案名称、保障范围'); return }
  const payload = { ...form }
  if (payload.effective_mode === 'immediate') payload.billing_mode = 'daily'
  saving.value = true
  try {
    let planId = editingId.value
    if (planId) await plansApi.updatePlan(planId, payload)
    else planId = (await plansApi.createPlan(payload)).id
    if (imageFile.value && planId) {
      try {
        await plansApi.uploadPlanImage(planId, imageFile.value)
      } catch (e) {
        // 方案本体已保存成功，图片失败单独提示，不要让用户误以为方案没存上
        ElMessage.warning(`方案已保存，但图片上传失败：${(e as Error).message}，可重新编辑上传`)
      }
    }
    ElMessage.success(editingId.value ? '方案已更新' : '保险方案已创建')
    resetForm()
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    saving.value = false
  }
}
function onEffectiveChange() {
  if (form.effective_mode === 'immediate') form.billing_mode = 'daily'
}

async function toggleStatus(item: InsurancePlan) {
  const next = item.status === 'active' ? 'paused' : 'active'
  try {
    await ElMessageBox.confirm(`确认${next === 'paused' ? '暂停' : '恢复'}该方案？`, '操作确认', { type: 'warning' })
  } catch { return }
  await plansApi.setPlanStatus(item.id, next)
  load()
}
async function removePlan(item: InsurancePlan) {
  try {
    await ElMessageBox.confirm(`确认删除「${item.name}」？`, '删除确认', { type: 'warning' })
  } catch { return }
  try {
    await plansApi.deletePlan(item.id)
    ElMessage.success('已删除')
    load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

const detailVisible = ref(false)
const detailItem = ref<InsurancePlan | null>(null)
function openDetail(item: InsurancePlan) {
  detailItem.value = item
  detailVisible.value = true
}

// ---- plan tiers (职业类别分档定价) ----
const tiersVisible = ref(false)
const tiersTarget = ref<InsurancePlan | null>(null)
const tiersList = ref<PlanTier[]>([])
// occupation_class（单数）= 定价键，取值只能来自 utils/occupation.ts；
// 上面 form.occupation_classes（复数）是保司条款里的展示用区间标签，与定价无关。
// 待提交的档位是一张可增删的表，而不是一行表单：一个还没分档的产品，若在保人员
// 分布在多个类别上，后端只接受「把这些类别一起提交」——页面必须做得到这件事。
interface TierDraft { occupation_class: OccupationClass; price: number; coverage: string }
const tierDrafts = ref<TierDraft[]>([])
function nextUncoveredClass(): OccupationClass {
  const used = new Set([...tiersList.value.map((t) => t.occupation_class), ...tierDrafts.value.map((d) => d.occupation_class)])
  return (OCCUPATION_CLASSES.find((c) => !used.has(c)) ?? OCCUPATION_CLASSES[0]) as OccupationClass
}
function addTierDraft() {
  tierDrafts.value.push({ occupation_class: nextUncoveredClass(), price: tiersTarget.value?.price ?? 0, coverage: '' })
}
function removeTierDraft(index: number) {
  tierDrafts.value.splice(index, 1)
}
async function openTiers(item: InsurancePlan) {
  tiersTarget.value = item
  tiersVisible.value = true
  tiersList.value = await plansApi.listPlanTiers(item.id)
  tierDrafts.value = []
  addTierDraft()
}
async function submitTier() {
  const target = tiersTarget.value
  if (!target) return
  const rows = tierDrafts.value
  if (!rows.length) { ElMessage.error('请先添加至少一档价格'); return }
  if (rows.some((r) => !(r.price >= 0))) { ElMessage.error('请输入有效价格'); return }
  const classes = rows.map((r) => r.occupation_class)
  const dup = classes.find((c, i) => classes.indexOf(c) !== i)
  if (dup) { ElMessage.error(`「${dup}」在本次提交里重复，请合并为一行`); return }
  try {
    await plansApi.createPlanTiers(rows.map((r) => ({ plan_id: target.id, ...r })))
    ElMessage.success(`已保存 ${rows.length} 档价格，将作为对应类别最新生效价格`)
    tiersList.value = await plansApi.listPlanTiers(target.id)
    tierDrafts.value = []
    addTierDraft()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}
</script>

<template>
  <div v-loading="loading" class="plans-admin-view">
    <PageCard title="录入保险公司方案" hint="即时生效方案自动按天计费；价格保存后同步到推广、保单和报表">
      <el-form :model="form" label-width="150px" class="plan-form">
        <el-form-item label="保险公司名称" required><el-input v-model="form.insurer" placeholder="如：平安财险" /></el-form-item>
        <el-form-item label="保司收件邮箱"><el-input v-model="form.insurer_email" placeholder="underwriting@example.com" /></el-form-item>
        <el-form-item label="保险方案名称" required><el-input v-model="form.name" placeholder="如：团体意外险·标准版" /></el-form-item>
        <el-form-item label="适用职业类别（展示用区间）">
          <el-select v-model="form.occupation_classes" style="width: 100%">
            <el-option v-for="r in PLAN_OCCUPATION_RANGE_OPTIONS" :key="r" :label="r" :value="r" />
          </el-select>
        </el-form-item>
        <el-form-item label="保障范围与额度" required class="wide"><el-input v-model="form.coverage" type="textarea" :rows="2" placeholder="如：意外身故/伤残50万，意外医疗5万" /></el-form-item>
        <el-form-item label="保险原价（元/人/周期）" required><el-input-number v-model="form.price" :min="0" :step="1" /></el-form-item>
        <el-form-item label="总返佣比例（0-1）"><el-input-number v-model="form.commission_rate" :min="0" :max="1" :step="0.01" /></el-form-item>
        <el-form-item label="平台利润（元/人/周期）"><el-input-number v-model="form.profit_amount" :min="0" :step="1" /></el-form-item>
        <el-form-item label="支付模式">
          <el-select v-model="form.payment_mode" style="width: 100%">
            <el-option label="企业直投" value="企业直投" />
            <el-option label="平台大保单" value="平台大保单" />
          </el-select>
        </el-form-item>
        <el-form-item label="生效模式">
          <el-select v-model="form.effective_mode" style="width: 100%" @change="onEffectiveChange">
            <el-option label="次日生效" value="next_day" />
            <el-option label="即时生效" value="immediate" />
          </el-select>
        </el-form-item>
        <el-form-item label="计费方式">
          <el-select v-model="form.billing_mode" :disabled="form.effective_mode === 'immediate'" style="width: 100%">
            <el-option label="按月计费" value="monthly" />
            <el-option label="按天计费" value="daily" />
          </el-select>
        </el-form-item>
        <el-form-item class="wide" label="方案图片（保障彩页，png/jpg/webp ≤10MB，投保单位和HR端可查看下载）">
          <div class="image-row">
            <input ref="imageInput" type="file" accept="image/png,image/jpeg,image/webp" @change="onImageChange" />
            <template v-if="editingId && editingHasImage">
              <el-button link type="primary" size="small" @click="plansApi.openPlanImage(editingId!)">查看当前图片</el-button>
              <el-button link type="danger" size="small" @click="removeImage">删除图片</el-button>
            </template>
            <small v-else-if="editingId" class="muted">当前方案未上传图片</small>
          </div>
        </el-form-item>
        <el-form-item class="wide">
          <el-button type="primary" :loading="saving" @click="submitForm">{{ editingId ? '保存修改' : '保存方案' }}</el-button>
          <el-button v-if="editingId" @click="resetForm">取消编辑</el-button>
        </el-form-item>
      </el-form>
    </PageCard>

    <PageCard title="已录入方案" :count="filtered.length" hint="保司结算底价 = 保险原价 ×（1-总返佣比例）">
      <div class="filter-row"><FilterBar v-model:search="search" /></div>
      <el-table :data="paged" size="small">
        <!-- 保司+方案合成一列：方案名是主信息，保司/邮箱折进小字行；
             保险原价/底价/利润/最低价/返佣是各自独立的金额指标，不合并 -->
        <el-table-column label="方案名称/保险公司" min-width="200">
          <template #default="{ row }">
            <div>{{ row.name }}</div>
            <div class="muted">{{ row.insurer }} · {{ row.insurer_email || '未设置保司邮箱' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="保险原价" width="100"><template #default="{ row }">{{ money(row.insurance_base_price) }}</template></el-table-column>
        <el-table-column label="保司结算底价" width="110"><template #default="{ row }">{{ money(row.policy_floor_price) }}</template></el-table-column>
        <el-table-column label="平台利润" width="100"><template #default="{ row }">{{ money(row.profit_amount) }}</template></el-table-column>
        <el-table-column label="销售最低价" width="110"><template #default="{ row }">{{ money(row.minimum_sale_price) }}</template></el-table-column>
        <el-table-column label="总返佣金额" width="120">
          <template #default="{ row }">
            <div>{{ money(row.total_commission_amount) }}</div>
            <small class="muted">{{ (row.total_commission_rate * 100).toFixed(1) }}%</small>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="80"><template #default="{ row }"><el-tag size="small" :type="row.status === 'active' ? 'success' : 'info'">{{ row.status === 'active' ? '启用' : '已暂停' }}</el-tag></template></el-table-column>
        <!-- 高频直显 + 低频收进显式「更多」菜单（同投保单位列表的收纳模式），
             绝不允许因列宽不足被裁掉 -->
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">查看</el-button>
            <el-button link type="primary" size="small" @click="editPlan(row)">修改</el-button>
            <el-button link type="primary" size="small" @click="openTiers(row)">类别价格</el-button>
            <el-dropdown class="op-more" trigger="click">
              <el-button link type="primary" size="small">更多<el-icon class="el-icon--right"><arrow-down /></el-icon></el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item @click="toggleStatus(row)">{{ row.status === 'active' ? '暂停' : '恢复' }}</el-dropdown-item>
                  <!-- dropdown 菜单被 teleport 到 body，scoped 样式够不着，红色只能内联 -->
                  <el-dropdown-item divided @click="removePlan(row)"><span style="color: var(--el-color-danger)">删除</span></el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
      </el-table>
      <TablePagination v-model:page="page" v-model:page-size="pageSize" :total="pagedTotal" />
    </PageCard>

    <PageCard title="收款账户管理" hint="一个账户可以被多个保司共用，余额按账户池化">
      <template #actions>
        <el-button type="primary" @click="openAccountCreate">＋ 新增收款账户</el-button>
      </template>
      <el-table :data="insurerAccounts" size="small">
        <!-- 备注名/开户行/账号/户名都是账户身份信息，合成一列；备注名可空，空时用户名顶上 -->
        <el-table-column label="收款账户" min-width="240">
          <template #default="{ row }">
            <div>{{ row.label || row.account_holder }}</div>
            <div class="muted">{{ row.bank_name }} · {{ row.account_no }}</div>
            <div v-if="row.label" class="muted">户名 {{ row.account_holder }}</div>
          </template>
        </el-table-column>
        <el-table-column label="绑定保司" min-width="200">
          <template #default="{ row }">
            <el-tag v-for="name in row.insurers" :key="name" size="small" style="margin-right: 6px">{{ name }}</el-tag>
            <span v-if="!row.insurers.length" class="muted">未绑定</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'active' ? 'success' : 'info'" size="small">{{ row.status === 'active' ? '启用' : '暂停' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="220" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openAccountEdit(row)">编辑</el-button>
            <el-button link type="primary" size="small" @click="toggleAccountStatus(row)">{{ row.status === 'active' ? '暂停' : '启用' }}</el-button>
            <el-button link type="primary" size="small" @click="openLinkCreate(row)">绑定保司</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="insurerAccountLinks.length" style="padding: 16px 20px 0">
        <p class="tier-hint">保司映射（点击解绑可改配到其他账户）：</p>
        <el-tag v-for="link in insurerAccountLinks" :key="link.id" closable style="margin: 0 8px 8px 0" @close="removeLink(link)">
          {{ link.insurer }}
        </el-tag>
      </div>
    </PageCard>

    <el-dialog v-model="accountFormVisible" :title="accountEditingId ? '编辑收款账户' : '新增收款账户'" width="480px">
      <el-form :model="accountForm" label-width="120px">
        <el-form-item label="账户备注名"><el-input v-model="accountForm.label" placeholder="如：平安/太平洋共用账户" /></el-form-item>
        <el-form-item label="开户行" required><el-input v-model="accountForm.bank_name" /></el-form-item>
        <el-form-item label="银行账号" required><el-input v-model="accountForm.account_no" /></el-form-item>
        <el-form-item label="账户名称" required><el-input v-model="accountForm.account_holder" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="accountFormVisible = false">取消</el-button>
        <el-button type="primary" @click="submitAccountForm">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="linkFormVisible" title="绑定保司到该账户" width="420px">
      <el-form :model="linkForm" label-width="100px">
        <el-form-item label="账户用途" required>
          <el-radio-group v-model="linkKind" @change="onLinkKindChange">
            <el-radio-button value="premium">保费（按保司）</el-radio-button>
            <el-radio-button value="usage">平台使用费</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="linkKind === 'premium'" label="保险公司" required>
          <el-select v-model="linkForm.insurer" filterable placeholder="请选择保险公司（取自保险产品）" style="width: 100%">
            <el-option v-for="ins in insurerOptions" :key="ins" :label="ins" :value="ins" />
          </el-select>
          <div class="muted" style="font-size: 12px; line-height: 1.5; margin-top: 4px">从已录入的保险产品中选择，确保与保单的保险公司完全一致。</div>
        </el-form-item>
        <el-form-item v-else label="说明">
          <span class="muted">绑定为平台使用费收款账户后，企业充值"使用费"时会看到该收款账户。</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="linkFormVisible = false">取消</el-button>
        <el-button type="primary" @click="submitLinkForm">绑定</el-button>
      </template>
    </el-dialog>

    <DetailModal v-model="detailVisible" title="保险方案计价详情">
      <template v-if="detailItem">
        <p><b>保险公司：</b>{{ detailItem.insurer }} · {{ detailItem.insurer_email || '未设置邮箱' }}</p>
        <p><b>保险原价：</b>{{ money(detailItem.insurance_base_price) }}</p>
        <p><b>总返佣：</b>{{ money(detailItem.total_commission_amount) }}（{{ (detailItem.total_commission_rate * 100).toFixed(1) }}%）</p>
        <p><b>保司结算底价：</b>{{ money(detailItem.policy_floor_price) }}</p>
        <p><b>平台利润：</b>{{ money(detailItem.profit_amount) }}</p>
        <p><b>销售最低价：</b>{{ money(detailItem.minimum_sale_price) }}</p>
        <p><b>计费规则：</b>{{ detailItem.effective_mode === 'immediate' ? '即时生效并按天计费' : detailItem.billing_mode === 'daily' ? '次日生效、按天计费' : '次日生效、按月计费' }}</p>
      </template>
    </DetailModal>

    <el-dialog v-model="tiersVisible" title="职业类别分档定价" width="680px">
      <p class="tier-hint">同一类别可录入多条记录，系统按创建时间取该类别最新一条生效价格用于该类别人员的定价计算；未单独设置的类别使用方案默认原价。</p>
      <el-table :data="tiersList" size="small" style="margin-bottom: 16px">
        <el-table-column prop="occupation_class" label="定价职业类别" width="110" />
        <el-table-column label="价格" width="100"><template #default="{ row }">{{ money(row.price) }}</template></el-table-column>
        <el-table-column prop="coverage" label="备注/保障范围" />
        <el-table-column label="状态" width="80"><template #default="{ row }"><el-tag size="small" :type="row.status === 'active' ? 'success' : 'info'">{{ row.status === 'active' ? '生效' : '停用' }}</el-tag></template></el-table-column>
      </el-table>
      <p class="tier-hint">本次新增（可一次提交多档）：产品从「不分档」改为分档时，在保人员涉及的类别需要一起配齐，否则接口会拒绝并告诉你还缺哪些类别。</p>
      <el-table :data="tierDrafts" size="small" style="margin-bottom: 12px">
        <el-table-column label="定价职业类别" width="140">
          <template #default="{ row }">
            <el-select v-model="row.occupation_class" size="small" style="width: 100%">
              <el-option v-for="c in OCCUPATION_CLASSES" :key="c" :label="c" :value="c" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="价格" width="150">
          <template #default="{ row }"><el-input-number v-model="row.price" :min="0" :step="1" size="small" controls-position="right" style="width: 100%" /></template>
        </el-table-column>
        <el-table-column label="备注">
          <template #default="{ row }"><el-input v-model="row.coverage" size="small" placeholder="选填" /></template>
        </el-table-column>
        <el-table-column label="" width="56">
          <template #default="{ $index }"><el-button link type="danger" size="small" @click="removeTierDraft($index)">移除</el-button></template>
        </el-table-column>
      </el-table>
      <el-button link type="primary" size="small" @click="addTierDraft">+ 再加一档</el-button>
      <template #footer>
        <el-button @click="tiersVisible = false">关闭</el-button>
        <el-button type="primary" @click="submitTier">提交本次新增（{{ tierDrafts.length }} 档）</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.plans-admin-view {
  display: grid;
  gap: 18px;
}
.plan-form {
  padding: 0 20px 20px;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0 20px;
}
.plan-form :deep(.wide) {
  grid-column: 1 / -1;
}
.filter-row {
  padding: 0 20px 14px;
}
.image-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.muted {
  color: var(--el-text-color-placeholder);
  font-size: 12px;
}
.op-more {
  margin-left: 12px;
  vertical-align: middle;
}
.tier-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin: 0 0 12px;
}
</style>
