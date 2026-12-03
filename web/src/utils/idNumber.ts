// 与 backend/core/id_number.py 的 is_valid_id_number 保持一致的 18 位身份证号校验
// （GB 11643 校验位算法），供前端在提交前就地提示，而不是等后端 400 才发现。
const WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
const CHECK_CODES = '10X98765432'

export function isValidIdNumber(value: string): boolean {
  const v = (value || '').trim().toUpperCase()
  if (!/^\d{17}[\dX]$/.test(v)) return false
  const year = Number(v.slice(6, 10))
  const month = Number(v.slice(10, 12))
  const day = Number(v.slice(12, 14))
  const birth = new Date(year, month - 1, day)
  if (birth.getFullYear() !== year || birth.getMonth() !== month - 1 || birth.getDate() !== day) return false
  if (birth.getTime() > Date.now()) return false
  let total = 0
  for (let i = 0; i < 17; i++) total += Number(v[i]) * WEIGHTS[i]
  return CHECK_CODES[total % 11] === v[17]
}

// 列表接口对非 admin 返回的是打码号（前 6 + `*` + 后 4，见 backend/routers/insured.py:83
// → core/id_number.py 的 mask_id_number）。搜索是在已加载的列表上做前端匹配，所以
// 企业账号把整张号粘进搜索框时，比的是 "110101********1237".includes("110101199001011237")，
// 永远为 false——人就在列表里，页面却说查无此人。被 `*` 盖掉的那几位前端没有，
// 恢复不了，只能把它当通配位。
//
// 口径：看得见的那几位照旧走子串匹配；此外按左对齐（从头输或整号粘贴）或右对齐
// （只记得后几位）各比一遍，`*` 位置一律放过。只落在被盖住那几位上的查询（比如单独
// 搜出生年）搜不到——这是实话；忽略位置做模糊匹配会把同城所有人都捞出来，比搜不到
// 更误导。
export function matchesMaskedIdNumber(stored: string, query: string): boolean {
  const m = (stored || '').trim().toUpperCase()
  const q = (query || '').trim().toUpperCase()
  if (!q) return true
  if (!m || q.length > m.length) return false
  if (m.includes(q)) return true
  const alignedAt = (offset: number) => [...q].every((ch, i) => m[offset + i] === '*' || m[offset + i] === ch)
  return alignedAt(0) || alignedAt(m.length - q.length)
}
