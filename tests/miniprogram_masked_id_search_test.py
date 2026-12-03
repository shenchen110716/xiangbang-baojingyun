"""小程序「员工」列表按身份证号搜索，号码打码后仍要能搜到人（2026-12-03）。

和网页端 fe1ca96 修掉的是同一条毛病，只是出口在小程序：

列表接口对非 admin 返回的是打码号（前 6 + `*` + 后 4，见 backend/routers/insured.py:83
→ core/id_number.py 的 mask_id_number）。而 miniprogram/pages/employees/employees.js
的 applyFilter 把 name/phone/id_number/position_name/actual_employer_name 拼成一条
字符串再 `includes` 匹配——企业账号把整张身份证号粘进搜索框，比的是
`"110101********1237".includes("110101199001011237")`，永远是 false，页面显示搜不到，
而这个人就在列表里。admin 看到的是明文，自测时很容易漏掉。

被 `*` 盖掉的那几位前端根本没有，不可能靠前端恢复。所以口径和网页端
web/src/utils/idNumber.ts 的 matchesMaskedIdNumber 完全一致：`*` 当通配位，按左对齐
（从头输或整号粘贴）或右对齐（只记得后几位）各比一遍；只落在中间被盖住那几位上的
查询（比如单独搜出生年）搜不到——这是实话，不是 bug，下面也把它钉成断言，免得哪天
有人"顺手优化"成忽略位置的模糊匹配，那会把同城所有人都捞出来，比搜不到更误导。

harness 用 node 直接 require 小程序真正跑的那两份代码（app.js 与
pages/employees/employees.js），驱动真实的 applyFilter()——不另抄一份匹配逻辑，
抄一遍就等于不再测线上那份；也因此这里的红是"整号搜不到本人"这个现象本身，
而不是"某个函数不存在"。
"""
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 真号（校验位真算过的 GB 11643，backend/core/id_number.py 的 is_valid_id_number
# 认得）与它们的打码形态。张三、李四前 6 位相同、后 4 位不同，这样"拿另一个人的
# 整号搜"才真的能区分开。王五的校验位是 X，用来钉住大小写不挑。
ZHANG_FULL = "110101199001011237"
ZHANG_MASKED = "110101********1237"
LI_FULL = "110101199202022346"
LI_MASKED = "110101********2346"
WANG_FULL = "11010119880808001X"
WANG_MASKED = "110101********001X"

# 列表里躺着的三条记录，字段和 /insured 列表接口返回、再经 employees.js 映射后
# 的形状一致（企业账号拿到的是打码号）。
ROWS = [
    {"name": "张三", "phone": "13800138000", "id_number": ZHANG_MASKED,
     "position_name": "高空作业", "actual_employer_name": "北京建工劳务",
     "position_id": 7, "status_display": "active"},
    {"name": "李四", "phone": "13900139000", "id_number": LI_MASKED,
     "position_name": "普工", "actual_employer_name": "上海安保服务",
     "position_id": 8, "status_display": "active"},
    {"name": "王五", "phone": "13700137000", "id_number": WANG_MASKED,
     "position_name": "电焊工", "actual_employer_name": "北京建工劳务",
     "position_id": 9, "status_display": "stopped"},
]

HARNESS = r"""
const path = require('path');
const ROOT = process.argv[2];
const payload = JSON.parse(process.argv[3]);

// 最小的小程序运行时：只要够 app.js / employees.js 在 require 时跑通即可。
let application = null;
let pageDef = null;
global.App = (def) => { application = def; };
global.Page = (def) => { pageDef = def; };
global.wx = {
  getStorageSync: () => '', setStorageSync: () => {}, removeStorageSync: () => {},
  getAccountInfoSync: () => ({ miniProgram: { envVersion: 'release' } }),
  getSystemInfoSync: () => ({}), onAppRoute: () => {}, request: () => {},
  showToast: () => {}, showModal: () => {}, navigateTo: () => {}, switchTab: () => {},
  reLaunch: () => {},
};
global.getApp = () => application;

require(path.join(ROOT, 'miniprogram/app.js'));
require(path.join(ROOT, 'miniprogram/pages/employees/employees.js'));

// 真实页面实例：方法全是 employees.js 里那一份，setData 按小程序语义合进 data。
function freshPage(rows) {
  const page = Object.assign({}, pageDef, {
    data: Object.assign({}, JSON.parse(JSON.stringify(pageDef.data)), { items: rows }),
    setData(patch) { Object.assign(this.data, patch); },
  });
  return page;
}

// 在搜索框里输 q，返回页面上实际还剩下谁（和用户肉眼看到的列表一致）。
function searchFor(rows, q) {
  const page = freshPage(rows);
  page.search({ detail: { value: q } });
  return page.data.filtered.map((item) => item.name);
}

const out = { search: {}, match: [], hasMatcher: typeof application.matchesMaskedIdNumber === 'function' };
for (const [label, q] of payload.queries) out.search[label] = searchFor(payload.rows, q);
for (const [stored, q] of (payload.pairs || [])) {
  out.match.push(out.hasMatcher ? application.matchesMaskedIdNumber(stored, q) : null);
}
console.log(JSON.stringify(out));
"""


def drive(queries, pairs=(), rows=None):
    """把搜索框里要输的内容交给小程序真实的页面代码跑一遍。"""
    payload = {"rows": rows if rows is not None else ROWS,
               "queries": list(queries), "pairs": [list(p) for p in pairs]}
    with tempfile.TemporaryDirectory(prefix="mp-id-search-") as folder:
        harness = Path(folder) / "harness.js"
        harness.write_text(HARNESS, encoding="utf-8")
        done = subprocess.run(["node", str(harness), str(ROOT), json.dumps(payload)],
                              capture_output=True, text=True,
                              env={**os.environ, "TZ": "Asia/Shanghai"})
    assert done.returncode == 0, f"harness 跑挂了：\n{done.stdout}\n{done.stderr}"
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_pasting_the_whole_id_finds_the_person():
    """这条就是用户报的现象：整号粘进搜索框，人在列表里却搜不出来。"""
    out = drive([("zhang", ZHANG_FULL), ("li", LI_FULL), ("wang", WANG_FULL)])
    assert out["search"]["zhang"] == ["张三"], (
        f"把整号 {ZHANG_FULL} 粘进小程序搜索框，列表里打码成 {ZHANG_MASKED} 的张三"
        f"没被搜出来——页面上剩下的是 {out['search']['zhang']}")
    assert out["search"]["li"] == ["李四"], (
        f"整号 {LI_FULL} 搜出来的是 {out['search']['li']}，"
        "前 6 位相同不等于同一个人，不能把张三也捞出来")
    assert out["search"]["wang"] == ["王五"], (
        f"校验位是 X 的整号 {WANG_FULL} 搜出来的是 {out['search']['wang']}")


def test_admin_plaintext_still_matches():
    """admin 拿到的是明文号，整号搜索一样要命中（不能只照顾打码那条路）。"""
    plain = [dict(ROWS[0], id_number=ZHANG_FULL), dict(ROWS[1], id_number=LI_FULL)]
    out = drive([("full", ZHANG_FULL), ("middle", "199001")], rows=plain)
    assert out["search"]["full"] == ["张三"], f"明文号整号搜不到：{out['search']['full']}"
    assert out["search"]["middle"] == ["张三"], (
        f"admin 的明文号按中间几位搜不到：{out['search']['middle']}")


def test_the_digits_you_can_see_still_work():
    """原来就能用的搜法一个都不能坏：后 4 位、前 6 位。"""
    out = drive([("tail", "1237"), ("head", "110101")])
    assert out["search"]["tail"] == ["张三"], f"只搜后 4 位 1237 没搜到张三：{out['search']['tail']}"
    assert out["search"]["head"] == ["张三", "李四", "王五"], (
        f"只搜前 6 位 110101 应当三个人都在，实得 {out['search']['head']}")


def test_other_fields_search_unchanged():
    """姓名、手机号、岗位、用工单位的搜法一行都没动。"""
    out = drive([("name", "李四"), ("phone", "13900139000"), ("position", "高空作业"),
                 ("employer", "北京建工劳务"), ("partial_phone", "1370013"),
                 ("empty", "")])
    assert out["search"]["name"] == ["李四"], f"按姓名搜坏了：{out['search']['name']}"
    assert out["search"]["phone"] == ["李四"], f"按手机号搜坏了：{out['search']['phone']}"
    assert out["search"]["position"] == ["张三"], f"按岗位搜坏了：{out['search']['position']}"
    assert out["search"]["employer"] == ["张三", "王五"], (
        f"按用工单位搜坏了：{out['search']['employer']}")
    assert out["search"]["partial_phone"] == ["王五"], (
        f"手机号搜一段坏了：{out['search']['partial_phone']}")
    assert out["search"]["empty"] == ["张三", "李四", "王五"], (
        f"空搜索等于不筛选，应当全部保留，实得 {out['search']['empty']}")


def test_the_hidden_digits_stay_hidden():
    """只落在被 `*` 盖住那几位上的查询必须搜不到，也不能反过来乱命中。

    这几位的信息前端没有。钉住搜不到，是为了防止被"优化"成忽略位置的模糊
    匹配——那样搜一个出生年会把同城所有人都捞出来，比搜不到更误导。
    """
    out = drive(
        [("birth_year", "1990"), ("birth_month", "199202"), ("too_long", ZHANG_FULL + "9")],
        pairs=[(ZHANG_MASKED, "1990"), (ZHANG_MASKED, ZHANG_FULL + "9"), (ZHANG_MASKED, "   ")],
    )
    assert out["search"]["birth_year"] == [], (
        f"只搜被盖住的出生年 1990 居然搜出了 {out['search']['birth_year']}——这是假阳性，不是能力")
    assert out["search"]["birth_month"] == [], (
        f"只搜被盖住的 199202 居然搜出了 {out['search']['birth_month']}")
    assert out["search"]["too_long"] == [], (
        f"比号码还长的输入不该命中，实得 {out['search']['too_long']}")
    assert out["match"] == [False, False, True], (
        "匹配口径必须和网页端 matchesMaskedIdNumber 一致："
        f"盖住位 false、超长 false、纯空白 true，实得 {out['match']}")


def test_messy_input_is_tolerated():
    """从别处复制常带空格；带 X 的号大小写也不能挑。"""
    out = drive([("padded", f"  {ZHANG_FULL}  "), ("lower_x", WANG_FULL.lower())])
    assert out["search"]["padded"] == ["张三"], (
        f"号码前后带空格就搜不到了：{out['search']['padded']}")
    assert out["search"]["lower_x"] == ["王五"], (
        f"校验位小写 x 搜不到（身份证的 X 不分大小写）：{out['search']['lower_x']}")


def test_matcher_lives_on_app_like_local_date():
    """小程序没有打包工具，共享口径只能挂在 app.js 上（和 app.localDate() 同一个用法）。"""
    out = drive([("probe", "1237")])
    assert out["hasMatcher"], (
        "app.js 上没有 matchesMaskedIdNumber——小程序不能 import web 那一份，"
        "共享方式就是 app.js 的全局方法，页面里 getApp() 之后 app.xxx(...) 调用")
    source = (ROOT / "miniprogram/app.js").read_text(encoding="utf-8")
    assert "matchesMaskedIdNumber(stored, query)" in source, "app.js 的方法签名不是 (stored, query)"


# 小程序里按身份证号搜索的入口。网页端那次的教训（用户报一处、实际三处）在这里同样
# 适用：清单少一个，就等于留一个"人在列表里却搜不到"的出口。目前只有员工列表一处，
# claims / claim-create / home 的搜索框都不碰身份证号。
ID_SEARCH_CONSUMERS = {
    "miniprogram/pages/employees/employees.js": "员工列表",
}


def test_every_id_search_box_routes_through_it():
    """函数修对了但页面没用上，等于没修。"""
    missing = []
    for path, label in ID_SEARCH_CONSUMERS.items():
        source = (ROOT / path).read_text(encoding="utf-8")
        if "matchesMaskedIdNumber" not in source:
            missing.append(f"{path}（{label}）")
    assert not missing, "这些按身份证号搜索的入口还在走纯 includes：" + "、".join(missing)


def test_no_page_matches_an_id_with_plain_includes():
    """新加的搜索框不许再拿 id_number 直接 includes——清单之外也堵住。"""
    offenders = []
    for path in sorted((ROOT / "miniprogram").rglob("*.js")):
        if "node_modules" in path.parts or "miniprogram_npm" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//") or "id_number" not in line:
                continue
            if ".includes(" in line and "matchesMaskedIdNumber" not in line:
                offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert not offenders, "这些地方还在用 includes 匹配打码的身份证号：" + "、".join(offenders)


def run():
    test_pasting_the_whole_id_finds_the_person()
    print("整号粘进搜索框能搜到本人、搜不到前 6 位相同的另一个人: OK")
    test_admin_plaintext_still_matches()
    print("admin 的明文号整号搜、中间位搜都照旧: OK")
    test_the_digits_you_can_see_still_work()
    print("后 4 位 / 前 6 位原有搜法照旧: OK")
    test_other_fields_search_unchanged()
    print("姓名 / 手机号 / 岗位 / 用工单位 / 空搜索一行未改: OK")
    test_the_hidden_digits_stay_hidden()
    print("被盖住的那几位搜不到，也没有假阳性: OK")
    test_messy_input_is_tolerated()
    print("带空格、校验位小写都能搜: OK")
    test_matcher_lives_on_app_like_local_date()
    print("共享口径挂在 app.js 上，和 app.localDate() 同一个用法: OK")
    test_every_id_search_box_routes_through_it()
    print(f"{len(ID_SEARCH_CONSUMERS)} 个按身份证号搜索的入口都走了这条匹配: OK")
    test_no_page_matches_an_id_with_plain_includes()
    print("小程序里再没有拿打码号直接 includes 的地方: OK")
    print("\nAll miniprogram masked id-number search tests: PASS")


if __name__ == "__main__":
    run()
