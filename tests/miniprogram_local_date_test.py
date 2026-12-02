"""小程序里「最早可选停保日」必须按本地自然日算，不能用 UTC（2026-12-03）。

日期选择器的 min/value 都是「本地自然日」语义，后端要的也是本地自然日
（最早操作日次日）。原来两处用 `new Date().toISOString().slice(0,10)` 取日期：

    miniprogram/pages/employees/employees.js:150      批量停保的 minStopDate
    miniprogram/pages/employee-edit/employee-edit.js:79  停保时间的 minTerminatedDate

toISOString() 给的是 UTC 日期。北京时间 00:00-07:59 操作时 UTC 还停在前一天，算出的
「最早可选日」会少一天——变成今天，而今天正是后端必拒的值。同仓的 batches.js 用本地
分量拼日期是对的，两种口径并存本身也是隐患，所以统一收到 app.localDate()。

和服务端 3e85b5e 修掉的是同一类「差一天」。这里把时钟固定在北京时间凌晨 2 点跑真实
代码，那个窗口就是唯一能看出差别的窗口。
"""
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 2026-12-03 02:00 北京 = 2026-12-02 18:00 UTC：UTC 还在 12-02，本地已是 12-03。
FIXED_UTC = "2026-12-02T18:00:00Z"
LOCAL_TODAY = "2026-12-03"
LOCAL_TOMORROW = "2026-12-04"

HARNESS = r"""
const path = require('path');
const ROOT = process.argv[2];

const RealDate = Date;
const FIXED = new RealDate(process.argv[3]);
class FrozenDate extends RealDate {
  constructor(...args) { if (args.length === 0) super(FIXED.getTime()); else super(...args); }
}
FrozenDate.now = () => FIXED.getTime();
global.Date = FrozenDate;

let application = null;
global.App = (def) => { application = def; };
global.wx = {
  getStorageSync: () => '', setStorageSync: () => {}, removeStorageSync: () => {},
  getSystemInfoSync: () => ({}), onAppRoute: () => {}, request: () => {},
};
global.getApp = () => application;

require(path.join(ROOT, 'miniprogram/app.js'));
console.log(JSON.stringify({
  today: application.localDate(),
  tomorrow: application.localDate(1),
  utc_way: new Date().toISOString().slice(0, 10),
}));
"""


def _run(tz):
    with tempfile.TemporaryDirectory(prefix="mp-localdate-") as folder:
        harness = Path(folder) / "harness.js"
        harness.write_text(HARNESS, encoding="utf-8")
        env = {**os.environ, "TZ": tz}
        done = subprocess.run(["node", str(harness), str(ROOT), FIXED_UTC],
                              capture_output=True, text=True, env=env)
        assert done.returncode == 0, f"app.js 跑挂了：{done.stderr}"
        return json.loads(done.stdout.strip().splitlines()[-1])


def test_local_date_is_local_not_utc():
    """北京时间凌晨 2 点：本地是 12-03，UTC 还是 12-02。必须按本地算。"""
    out = _run("Asia/Shanghai")
    assert out["utc_way"] != LOCAL_TODAY, (
        f"前提不成立：这个时刻 UTC 与本地应当不同日，实得 {out}")
    assert out["today"] == LOCAL_TODAY, f"localDate() 应给本地今天 {LOCAL_TODAY}，实得 {out['today']}"
    assert out["tomorrow"] == LOCAL_TOMORROW, (
        f"localDate(1) 应给本地明天 {LOCAL_TOMORROW}，实得 {out['tomorrow']}"
        "——给成今天的话，后端会拒掉这个停保日")


def test_month_and_year_rollover():
    """跨月、跨年的加一天也要对（setDate 负责进位，别自己拼字符串）。"""
    harness_cases = {
        "2026-12-31T16:30:00Z": ("2027-01-01", "2027-01-02"),  # 北京 2027-01-01 00:30
        "2026-11-30T16:30:00Z": ("2026-12-01", "2026-12-02"),
    }
    for instant, (today, tomorrow) in harness_cases.items():
        with tempfile.TemporaryDirectory(prefix="mp-localdate-") as folder:
            harness = Path(folder) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            done = subprocess.run(["node", str(harness), str(ROOT), instant],
                                  capture_output=True, text=True,
                                  env={**os.environ, "TZ": "Asia/Shanghai"})
            assert done.returncode == 0, done.stderr
            out = json.loads(done.stdout.strip().splitlines()[-1])
            assert (out["today"], out["tomorrow"]) == (today, tomorrow), (instant, out)


def test_no_page_computes_dates_from_utc():
    """两处调用点真的换过来了，而且没人再用 toISOString 取日期。"""
    offenders = []
    for path in sorted((ROOT / "miniprogram").rglob("*.js")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            # 注释里提 toISOString 是在解释为什么不能用它，不算违例
            if "toISOString" in line and not line.strip().startswith("//"):
                offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert not offenders, "这些文件还在用 UTC 取日期：" + "、".join(offenders)
    for page, field in (("employees/employees", "minStopDate"),
                        ("employee-edit/employee-edit", "minTerminatedDate")):
        source = (ROOT / f"miniprogram/pages/{page}.js").read_text(encoding="utf-8")
        assert "app.localDate(1)" in source, f"{page}.js 没有改用 app.localDate(1)（{field}）"


def run():
    test_local_date_is_local_not_utc()
    print("凌晨 2 点算出的是本地明天，不是今天: OK")
    test_month_and_year_rollover()
    print("跨月跨年加一天正确: OK")
    test_no_page_computes_dates_from_utc()
    print("全仓再没有用 UTC 取日期的地方: OK")
    print("\nAll miniprogram local-date tests: PASS")


if __name__ == "__main__":
    run()
