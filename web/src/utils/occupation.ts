// 职业等级词表的前端唯一镜像，对应 backend/core/occupation.py。
//
// 这四个值是**定价键**：保费按它查套餐分档价。在收口之前，这份数组在
// PositionsView.vue / InsurerPortalView.vue / PlansAdminView.vue 各自抄了一份，
// 审核弹窗的默认值还是一个压根不存在的 `3类`——选中它提交，后端查不到分档，
// 静默按基准价收费（线上最严重的一档是少收 6 倍）。
//
// 所以前端只许有这一份。tests/occupation_class_single_source_test.py 会同时断言：
// ① 这里的字面量与 Python 侧逐字相等；② web/src 下别处不再出现这些字面量。
// 改任何一个值，必须同时改 backend/core/occupation.py，否则测试立刻变红。

export const OCCUPATION_CLASSES = ['1-3类', '4类', '5类', '超5类'] as const

export type OccupationClass = (typeof OCCUPATION_CLASSES)[number]

/** 尚未定级。是流程状态，不是定价键——不要把它塞进分档价下拉框。 */
export const PENDING_OCCUPATION_CLASS = '待定'

/** 岗位 / 参保人两张业务表允许的全部取值（档位 + 未定级）。 */
export const ASSIGNABLE_OCCUPATION_CLASSES = [
  ...OCCUPATION_CLASSES,
  PENDING_OCCUPATION_CLASS,
] as const

/**
 * 保险方案的「适用职业类别」区间标签，**纯展示**，与上面的定价键不是一回事。
 *
 * 它是 `insurance_plans.occupation_classes`（复数）——保司在条款里写的承保范围，
 * 比如「1-4类」。系统从不拿它定价，定价只认 `plan_tiers.occupation_class`（单数）。
 * 单复数差一个字母、含义完全不同，是这次返工的起因之一，所以两者在类型、命名和
 * 这段注释上都刻意分开放。
 *
 * 选项清单按生产实际用量裁剪过：线上两个在售方案的 occupation_classes 都是「1-4类」，
 * 没有任何方案用过「1-3类」，而它又与定价键 OCCUPATION_CLASSES[0] 完全同形——留在下拉框里
 * 只会让人把展示区间和定价键看成一回事（本次返工的起因之一），故删除。
 */
export const PLAN_OCCUPATION_RANGE_OPTIONS = ['1-4类', '1-6类', '指定岗位核保'] as const
