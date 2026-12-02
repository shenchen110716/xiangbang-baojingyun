"""小程序「资金与发票」页必须按后端的「不可知」口径渲染定价异常（2026-12-03）。

后端算不出保费时，/billing 专门多出一行，四个金额给 None 而不是 0
（routers/reports.py:267；源码注释原话「前端据此改渲染文案」），并且这行被放在
**最前面**。电脑端照做了（FinanceView.vue:37/109/174/336：排除出合计、显示
「金额不可用」、禁用提交），小程序没有：

    billing.js:5   Number(item.balance || 0).toFixed(2)   → null 渲染成 "0.00"
    billing.js:28  this.data.items[0]                     → 正好取到那行异常账户

于是企业用户看到一张 ¥0.00 的账户卡，对着它走完三个弹窗填抬头/税号/金额，最后才
撞上后端那条 409（invoices.py:141）。钱没写坏（写接口有闸门），但数字是错的、
路是白走的。

这条测试两段都要：
  1. 用真实 fixture 让真实的 /billing 吐出真实的异常行（钉住契约）；
  2. 把那份真实返回体喂给真实的 billing.js（node 跑，桩只有 wx/getApp 两个宿主 API），
     断言它渲染成「金额不可用」而不是 0.00，且在全是异常时当场拦住开票、不发 POST。
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mktemp(suffix='.db')}"
os.environ.setdefault("ID_ENCRYPTION_KEY", "miniprogram-billing-test-key")
os.environ["INTEGRATION_MODE"] = "mock"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app, startup  # noqa: E402
from backend.core.business_time import business_now, business_today  # noqa: E402
from backend.core.db import SessionLocal  # noqa: E402
from backend.core.security import pwd  # noqa: E402
from backend.models import (  # noqa: E402
    Enterprise, EnterprisePremiumAccount, InsurancePlan, Insurer, InsuredPerson,
    InsurerAccount, InsurerAccountLink, PlanTier, Policy, PolicyMember, User, WorkPosition,
)

startup()
client = TestClient(app)

# 校验位真算过，不然人员在插库前就被拦掉
ID_DIRTY = "110101199002031233"

# 只桩 wx / getApp 两个宿主 API，billing.js 本体原样 require 进来跑。
HARNESS = r"""
const fs = require('fs');
const path = require('path');
const ROOT = process.argv[2];
const payload = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));

const calls = [], modals = [], toasts = [];
const appStub = {
  request(p, options = {}) {
    calls.push({ path: p, method: options.method || 'GET' });
    if (p === '/billing') return Promise.resolve(payload);
    if (p === '/invoices') return Promise.resolve([]);
    return Promise.resolve({});
  },
  share: () => ({}),
  globalData: { apiBase: 'https://example.com/api' },
};
let page = null;
global.getApp = () => appStub;
global.Page = (def) => { page = def; };
global.wx = {
  // 真机上用户点"取消"就是 confirm:false；这里一律当取消，只看它有没有走到这一步
  showModal: (opts) => { modals.push({ title: opts.title, content: opts.content || '' }); if (opts.success) opts.success({ confirm: false }); },
  showToast: (opts) => { toasts.push({ title: opts.title }); },
  navigateTo: () => {},
};

require(path.join(ROOT, 'miniprogram/pages/billing/billing.js'));
page.setData = function (patch) { Object.assign(this.data, patch); };
page.load().then(() => {
  page.invoice();
  console.log(JSON.stringify({ items: page.data.items, modals, toasts, calls }));
}).catch((error) => { console.error(error); process.exit(2); });
"""


def _setup():
    today = business_today()
    now = business_now()
    with SessionLocal() as s:
        insurer = Insurer(name="甲保司", status="active")
        account = InsurerAccount(label="甲保司收款账户", status="active")
        s.add_all([insurer, account])
        s.flush()
        s.add(InsurerAccountLink(insurer="甲保司", insurer_id=insurer.id, account_id=account.id))
        # 只配了 4类 一档的产品：定「超5类」的人在这里必须报错，不许回落到基准价。
        plan = InsurancePlan(name="半档产品", insurer="甲保司", insurer_id=insurer.id,
                             insurer_email="underwriting@example.com", price=50.0,
                             commission_rate=0, profit_amount=0, status="active",
                             billing_mode="monthly", effective_mode="immediate")
        ent = Enterprise(name="定价异常企业", status="active", usage_balance=100000.0)
        s.add_all([plan, ent])
        s.flush()
        s.add_all([
            PlanTier(plan_id=plan.id, occupation_class="4类", price=90.0, status="active"),
            EnterprisePremiumAccount(enterprise_id=ent.id, account_id=account.id, balance=5000.0),
            User(username="mp_billing_ent", password_hash=pwd.hash("test1234"), name="企业主",
                 role="enterprise", enterprise_id=ent.id, is_owner=True),
        ])
        position = WorkPosition(enterprise_id=ent.id, name="缺档岗位", plan_id=plan.id,
                                occupation_class="超5类", status="approved")
        s.add(position)
        s.flush()
        person = InsuredPerson(enterprise_id=ent.id, name="缺档人员", id_number=ID_DIRTY,
                               position_id=position.id, occupation_class="超5类",
                               status="active", created_at=now)
        policy = Policy(policy_no="POL-MP-0001", enterprise_id=ent.id, plan_id=plan.id,
                        status="active", start_date=today.isoformat())
        s.add_all([person, policy])
        s.flush()
        # 绕过参保闸门直插在保成员 —— 模拟修复前就带着坏等级在保的存量数据，
        # 这是 premium_account_view 抛 PricingUnavailable 的真实来源。
        member = PolicyMember(policy_id=policy.id, person_id=person.id, rate_snapshot_json="{}",
                              effective_at=now - timedelta(days=5), status="active")
        s.add(member)
        s.commit()
        return member.id


def _login():
    resp = client.post("/api/auth/login", json={
        "username": "mp_billing_ent", "password": "test1234", "portal": "enterprise"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _billing(headers):
    resp = client.get("/api/billing", headers=headers)
    assert resp.status_code == 200, f"/billing 不许整页报错，实得 {resp.status_code} {resp.text}"
    return resp.json()


def _run_page(payload):
    with tempfile.TemporaryDirectory(prefix="mp-billing-") as folder:
        harness = Path(folder) / "harness.js"
        data = Path(folder) / "billing.json"
        harness.write_text(HARNESS, encoding="utf-8")
        data.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        done = subprocess.run(["node", str(harness), str(ROOT), str(data)],
                              capture_output=True, text=True)
        assert done.returncode == 0, f"billing.js 跑挂了：{done.stderr}"
        return json.loads(done.stdout.strip().splitlines()[-1])


MEMBER_ID = _setup()
HEADERS = _login()


def test_backend_still_reports_unknown_not_zero():
    """契约：定价异常行的四个金额是 null（不可知），不是 0，而且排在最前面。"""
    rows = _billing(HEADERS)
    first = rows[0]
    assert first["pricing_error"], f"第一行应是定价异常行，实得 {first['account']}"
    assert first["status"] == "定价异常", first["status"]
    for key in ("balance", "recharged", "available", "premium_consumed"):
        assert first[key] is None, f"{key} 必须是 null（不可知），实得 {first[key]!r}"


def test_miniprogram_renders_unavailable_instead_of_zero():
    """小程序不许把 null 渲染成 ¥0.00。"""
    rendered = _run_page(_billing(HEADERS))
    bad = rendered["items"][0]
    # 先断主张本身（而不是先断新字段在不在），修复前这里的报错就是故障现象原文
    assert not bad.get("balance_text"), (
        f"定价异常行渲染出了金额 ¥{bad.get('balance_text')} —— 把「算不出来」伪装成「刚好用完」")
    assert bad.get("amount_unavailable") is True, bad
    assert bad.get("status_class") == "tag-danger", f"异常行的状态标签不该是成功色，实得 {bad.get('status_class')}"
    assert bad["pricing_error"], "原因文案必须传到视图层"


def test_miniprogram_blocks_invoicing_and_sends_no_request():
    """全是定价异常时，当场说明原因，不让用户白填三个弹窗，也不发 POST。"""
    rendered = _run_page(_billing(HEADERS))
    titles = [m["title"] for m in rendered["modals"]]
    assert titles and titles[0] == "暂不能申请发票", f"应先拦住，实得弹窗顺序 {titles}"
    assert "发票抬头" not in titles, "拦住之后不该再弹抬头输入"
    assert rendered["modals"][0]["content"], "必须带上后端给的原因文案"
    posts = [c for c in rendered["calls"] if c["path"] == "/invoices" and c["method"] == "POST"]
    assert not posts, f"被拦住还发了写请求：{posts}"


def test_normal_account_still_invoiceable():
    """修复不能把正常路径堵死：没有定价异常时照常进开票流程、照常显示金额。"""
    # premium_account_view 只看 status=='active' 的保单：把这张脏保单退保，
    # 这家企业就回到可定价状态（member 的历史照常留着，不靠删数据造干净态）。
    with SessionLocal() as s:
        s.get(Policy, s.get(PolicyMember, MEMBER_ID).policy_id).status = "expired"
        s.commit()
    rows = _billing(HEADERS)
    assert not any(r["pricing_error"] for r in rows), "前提不成立：此时不应再有定价异常"
    rendered = _run_page(rows)
    premium = next(x for x in rendered["items"] if x["account_type"] == "premium")
    assert premium["amount_unavailable"] is False, premium
    assert premium["balance_text"] == f"{premium['balance']:.2f}", premium
    assert premium["status_class"] == "tag-success", premium
    titles = [m["title"] for m in rendered["modals"]]
    assert titles and titles[0] == "发票抬头", f"正常账户应直接进开票流程，实得 {titles}"


def test_view_layer_consumes_pricing_error():
    """wxml 里必须真的有这两个分支 —— 只改 js 不改视图等于没改。"""
    wxml = (ROOT / "miniprogram/pages/billing/billing.wxml").read_text(encoding="utf-8")
    assert "item.amount_unavailable" in wxml, "billing.wxml 没有「金额不可用」分支"
    assert "item.pricing_error" in wxml, "billing.wxml 没有渲染原因文案"
    assert "tag tag-success" not in wxml, "状态标签还是硬编码的成功色"


def run():
    test_backend_still_reports_unknown_not_zero()
    print("后端定价异常行仍是 null 且排在最前: OK")
    test_miniprogram_renders_unavailable_instead_of_zero()
    print("小程序渲染「金额不可用」而不是 ¥0.00: OK")
    test_miniprogram_blocks_invoicing_and_sends_no_request()
    print("全异常时当场拦住开票且不发写请求: OK")
    test_normal_account_still_invoiceable()
    print("正常账户照常显示金额、照常能开票: OK")
    test_view_layer_consumes_pricing_error()
    print("wxml 真的接上了这两个分支: OK")
    print("\nAll miniprogram billing pricing-error tests: PASS")


if __name__ == "__main__":
    run()
