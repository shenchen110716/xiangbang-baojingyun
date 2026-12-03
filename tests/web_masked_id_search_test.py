"""网页端「按身份证号搜索」在号码打码后仍要能搜到人（2026-12-03）。

列表接口对非 admin 返回的是打码号（前 6 + `*` + 后 4，见
backend/routers/insured.py:83 → core/id_number.py 的 mask_id_number）。而
web/src/views/insured/WorkersView.vue 的搜索是在已加载的列表上做纯前端
`includes` 匹配——企业账号把整张身份证号粘进搜索框，比的是
`"110101********1237".includes("110101199001011237")`，永远是 false，页面
显示「查无此人」，而这个人就在列表里。admin 看到的是明文，所以这条缺口只
在企业账号身上出现，自测时很容易漏掉。而保司门户（InsurerPortalView）更彻底——
backend/routers/insurer_portal.py:106 对保司一律打码，连 admin 那条退路都没有。

被 `*` 盖掉的那几位前端根本没有，不可能靠前端恢复。所以口径是：`*` 当通配
位，按左对齐（从头输或整号粘贴）或右对齐（只记得后几位）比一遍；只落在中间
被盖住那几位上的查询（比如单独搜出生年）搜不到——这是实话，不是 bug，下面
也把它钉成断言，免得哪天有人"顺手优化"成模糊匹配。
"""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UTIL = ROOT / "web/src/utils/idNumber.ts"

# 真号（校验位真算过的 GB 11643）与它的打码形态。两个人前 6 位相同、后 4 位
# 不同，这样"拿另一个人的整号搜"才能真的区分开。
FULL_ID = "110101199001011237"
MASKED_ID = "110101********1237"
OTHER_FULL_ID = "110101199202022346"

# node 24 原生跑 .ts（类型擦除），所以 harness 直接 import 页面用的那份真代码，
# 不另抄一遍匹配逻辑——抄一遍就等于不再测线上那份。
HARNESS = """
import {{ matchesMaskedIdNumber }} from {util!r};
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify(cases.map((c: any) => matchesMaskedIdNumber(c[0], c[1]))));
"""


def ask(cases):
    """把 [(列表里的号, 搜索框里输入的), …] 交给真实的匹配函数跑一遍。"""
    source = HARNESS.format(util=str(UTIL))
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "harness.ts"
        script.write_text(source, encoding="utf-8")
        proc = subprocess.run(
            ["node", str(script), json.dumps(cases)],
            capture_output=True, text=True, cwd=str(ROOT),
        )
    assert proc.returncode == 0, f"harness 跑挂了：\n{proc.stdout}\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_pasting_the_whole_id_finds_the_person():
    """这条就是用户报的那个现象：整号粘进去，人在列表里却搜不出来。"""
    hit, other, admin_plaintext = ask([
        [MASKED_ID, FULL_ID],
        [MASKED_ID, OTHER_FULL_ID],
        [FULL_ID, FULL_ID],
    ])
    assert hit, f"把整号 {FULL_ID} 粘进搜索框，打码成 {MASKED_ID} 的本人没被搜出来"
    assert not other, "拿另一个人的整号搜，却把这个人也搜出来了（前 6 位相同不等于同一个人）"
    assert admin_plaintext, "admin 看到的是明文号，整号搜索也必须能命中"


def test_the_digits_you_can_see_still_work():
    """原来就能用的搜法一个都不能坏：后 4 位、前 6 位、明文里的中间几位。"""
    tail, head, admin_middle = ask([
        [MASKED_ID, "1237"],
        [MASKED_ID, "110101"],
        [FULL_ID, "199001"],
    ])
    assert tail, "只搜后 4 位 1237 没搜到"
    assert head, "只搜前 6 位 110101 没搜到"
    assert admin_middle, "admin 的明文号按中间几位搜没搜到"


def test_messy_input_is_tolerated():
    """用户从别处复制过来常带空格；带 X 的号大小写也不能挑。"""
    padded, lower_x = ask([
        [MASKED_ID, f"  {FULL_ID}  "],
        ["110101********123X", "11010119900101123x"],
    ])
    assert padded, "号码前后带空格就搜不到了"
    assert lower_x, "校验位小写 x 搜不到（身份证的 X 不分大小写）"


def test_the_hidden_digits_stay_hidden():
    """只落在被 * 盖住那几位上的查询必须搜不到，也不能反过来乱命中。

    这几位的信息前端没有。钉住 false，是为了防止被"优化"成忽略位置的模糊
    匹配——那样搜一个出生年会把同城所有人都捞出来，比搜不到更误导。
    """
    birth_year, longer_than_id, empty = ask([
        [MASKED_ID, "1990"],
        [MASKED_ID, FULL_ID + "9"],
        [MASKED_ID, "   "],
    ])
    assert not birth_year, "只搜被盖住的出生年居然命中了——这是假阳性，不是能力"
    assert not longer_than_id, "比号码还长的输入不该命中"
    assert empty, "空搜索等于不筛选，应当全部保留"


# 按身份证号搜索的前端入口。这条清单是这次修复的真正产出：用户只报了参保员工
# 列表一处，真查下去有三处同一条毛病——而保司门户那处比报上来的更严重，因为
# backend/routers/insurer_portal.py:106 对保司一律打码，没有 admin 看明文那条
# 退路。清单少一个，就等于留一个"人在列表里却查无此人"的出口。
ID_SEARCH_CONSUMERS = {
    "web/src/views/insured/WorkersView.vue": "参保员工列表",
    "web/src/views/insured/WorkRelationsView.vue": "用工关系列表",
    "web/src/views/insurer-portal/InsurerPortalView.vue": "保司核保视图",
}


def test_every_id_search_box_routes_through_it():
    """函数修对了但页面没用上，等于没修——顺手把 includes 的老路堵死。"""
    missing = []
    for path, label in ID_SEARCH_CONSUMERS.items():
        source = (ROOT / path).read_text(encoding="utf-8")
        if "matchesMaskedIdNumber" not in source:
            missing.append(f"{path}（{label}）")
    assert not missing, "这些按身份证号搜索的入口还在走纯 includes：" + "、".join(missing)


def test_no_frontend_matches_an_id_with_plain_includes():
    """新加的搜索框不许再拿 id_number 直接 includes——清单之外也堵住。"""
    offenders = []
    for path in sorted((ROOT / "web/src").rglob("*.vue")) + sorted((ROOT / "web/src").rglob("*.ts")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//") or "id_number" not in line:
                continue
            if ".includes(" in line and "matchesMaskedIdNumber" not in line:
                offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert not offenders, "这些地方还在用 includes 匹配打码的身份证号：" + "、".join(offenders)


def run():
    test_pasting_the_whole_id_finds_the_person()
    print("整号粘进搜索框能搜到本人、搜不到别人: OK")
    test_the_digits_you_can_see_still_work()
    print("后 4 位 / 前 6 位 / 明文中间位原有搜法照旧: OK")
    test_messy_input_is_tolerated()
    print("带空格、校验位小写都能搜: OK")
    test_the_hidden_digits_stay_hidden()
    print("被盖住的那几位搜不到，也没有假阳性: OK")
    test_every_id_search_box_routes_through_it()
    print(f"{len(ID_SEARCH_CONSUMERS)} 个按身份证号搜索的入口都走了这条匹配: OK")
    test_no_frontend_matches_an_id_with_plain_includes()
    print("前端再没有拿打码号直接 includes 的地方: OK")
    print("\nAll web masked id-number search tests: PASS")


if __name__ == "__main__":
    run()
