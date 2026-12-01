"""P3 合规硬化 smoke（story-p3-compliance AC1–AC7、AC10）。

既有模式：tempfile 临时 SQLite、import backend 之前设 DATABASE_URL、自带
run()；HTTP 面复用 openapi_foundation_smoke 的进程内 ASGI 驱动器与 v2
签名助手，管理端点按惯例直接调 router/service 函数。

覆盖：
- AC1 + story-p3b 迁移在隔离 SQLite 上一路跑到 head：加列 + 回填，然后
  **DROP 明文列**、申报快照列改名并就地脱敏；回填幂等可重跑（第二次
  0 行，在存量形态的库上单独验）；真实 PostgreSQL 验证由编排方做。
- AC2 各写入路径（管理端新增/改证件号/批量、开放平台申报落库）明文 +
  hash + cipher 同事务三处一致（ORM 事件双写层）。
- AC3 读路径：hash 查重/查询、cipher 解密展示；story-p3b 之后密文空
  **不再回退明文**（明文列已删，只返回空串且不抛异常）；backend 源码
  静态扫描不再出现明文等值查询。
- AC4/AC5 导出默认脱敏；明文导出仅 admin + 显式参数 + 每次落一条审计。
- AC6 insured:read_sensitive 的明文来自密文列解密（清空明文列仍可读）。
- AC7 轮换：新旧 secret 7 天双活，超期旧 secret 40100，审计落账。
- 红线：全量出口搜明文——请求日志、审计 detail、webhook 事件体、申报
  拒绝原因、以及运行期间收集的全部错误响应文本。
"""
import asyncio
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("ID_ENCRYPTION_KEY", "openapi-compliance-smoke-key")

from openapi_foundation_smoke import http_call, signed_call  # noqa: E402
from openapi_write_smoke import make_id  # noqa: E402

P2_HEAD = "d8e3f6a2b9c4"

RAW_MAIN = make_id("34012319900101123")     # 主测试人员
RAW_SECOND = make_id("34012319900101124")   # 改证件号目标
RAW_BULK = make_id("34012319900101125")     # 批量添加
RAW_DECL = make_id("34012319900101126")     # 开放平台申报
RAW_LEGACY = make_id("34012319900101127")   # 迁移前存量行（仅明文）
RAW_POLICY = make_id("34012319900101128")   # 保单导出人员
ALL_RAW = [RAW_MAIN, RAW_SECOND, RAW_BULK, RAW_DECL, RAW_LEGACY, RAW_POLICY]

# 运行期间收集的错误响应文本（红线断言用）。
_error_texts: list[str] = []


def _collect_error(payload) -> None:
    if payload is not None:
        _error_texts.append(json.dumps(payload, ensure_ascii=False, default=str))


async def _drain_async(resp) -> bytes:
    chunks = []
    async for chunk in resp.body_iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode())
    return b"".join(chunks)


def drain(resp) -> bytes:
    """读出 StreamingResponse 的完整字节内容。"""
    return asyncio.run(_drain_async(resp))


def xlsx_cells(data: bytes) -> list[list]:
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(data))
    return [[cell.value for cell in row] for row in book.active.iter_rows()]


def _issue(session, admin, **kwargs):
    from backend.routers.openapi_admin import (
        OpenApiClientIssueIn, issue_openapi_client,
    )
    return issue_openapi_client(OpenApiClientIssueIn(**kwargs),
                                user=admin, session=session)


def _ping(app, key_id: str, secret: str):
    (status, payload, _), _ = signed_call(app, secret, key_id,
                                          "GET", "/openapi/v1/ping")
    return status, payload


# ---------------------------------------------------------------- AC1 迁移

def test_migration_on_isolated_sqlite(folder):
    """AC1 + story-p3b：stamp P2 head 后 upgrade head，一路跑到 p3b。

    p3b 之后的终态断言（与 P3 时期相反，注意别手滑改回去）：
    - insured_people.id_number 明文列**必须消失**；
    - 存量明文必须已经搬进 cipher 且能解回原值——这是「删列前先回填」
      真的生效的证据（迁移里还有一道 orphan 校验兜底）；
    - openapi_declaration_items.id_number 改名 id_number_masked，存量
      全号就地脱敏成前 3 后 4。
    """
    from backend.core.id_number import (
        id_decrypt, id_hash, mask_id_number_openapi,
    )

    mig_db = Path(folder) / "mig.db"
    with sqlite3.connect(mig_db) as conn:
        # occupation_class 带上代表性脏值：occupation-class-unification
        # （b8f3c6d9e41a）要在这里规范化存量数据，不只加约束。
        conn.execute(
            "CREATE TABLE insured_people ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "enterprise_id INTEGER, name VARCHAR(80),"
            "id_number VARCHAR(40) DEFAULT '',"
            "occupation_class VARCHAR(20) DEFAULT '')")
        conn.execute("INSERT INTO insured_people (enterprise_id, name, id_number, occupation_class) "
                     "VALUES (1, '甲', ?, '3类')", (RAW_MAIN,))
        conn.execute("INSERT INTO insured_people (enterprise_id, name, id_number, occupation_class) "
                     "VALUES (1, '乙', ?, NULL)", (RAW_SECOND,))
        conn.execute("INSERT INTO insured_people (enterprise_id, name, id_number, occupation_class) "
                     "VALUES (1, '丙·无证件号', '', '')")
        # 岗位与分档价两张表：前者允许未定级，后者不允许，规范化规则因此不同。
        conn.execute("CREATE TABLE work_positions ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                     "occupation_class VARCHAR(20) DEFAULT '')")
        for value in ("'3类'", "''", "NULL", "'某未知值'", "'待定'", "'5类'"):
            conn.execute(f"INSERT INTO work_positions (occupation_class) VALUES ({value})")
        conn.execute("CREATE TABLE plan_tiers ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                     "occupation_class VARCHAR(20) DEFAULT '')")
        for value in ("'3类'", "'4类'"):
            conn.execute(f"INSERT INTO plan_tiers (occupation_class) VALUES ({value})")
        # p3b 还要脱敏 + 改名申报快照列。这张桩表故意存一个全号——它正是
        # p3b 要擦掉的东西，少了这张表这半条迁移等于没被测到。
        conn.execute(
            "CREATE TABLE openapi_declaration_items ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "name VARCHAR(80),"
            "id_number VARCHAR(40) NOT NULL DEFAULT '')")
        conn.execute("INSERT INTO openapi_declaration_items (name, id_number) "
                     "VALUES ('申报存量', ?)", (RAW_DECL,))
        conn.execute("INSERT INTO openapi_declaration_items (name, id_number) "
                     "VALUES ('申报空号', '')")

    env = {**os.environ, "DATABASE_URL": f"sqlite:///{mig_db}"}
    for args in (["stamp", P2_HEAD], ["upgrade", "head"]):
        proc = subprocess.run([sys.executable, "-m", "alembic", *args],
                              cwd=ROOT, env=env, capture_output=True, text=True)
        assert proc.returncode == 0, f"alembic {args} failed:\n{proc.stdout}\n{proc.stderr}"

    heads = subprocess.run([sys.executable, "-m", "alembic", "heads"],
                           cwd=ROOT, env=env, capture_output=True, text=True)
    head_lines = [l for l in heads.stdout.splitlines() if l.strip()]
    assert len(head_lines) == 1, f"must keep a single alembic head:\n{heads.stdout}"

    with sqlite3.connect(mig_db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(insured_people)")}
        assert {"id_number_hash", "id_number_cipher"} <= cols, cols
        assert "id_number" not in cols, \
            f"story-p3b：明文列必须已被 DROP，实际还在：{sorted(cols)}"
        indexes = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        assert "ix_insured_people_id_number_hash" in indexes, indexes
        rows = list(conn.execute(
            "SELECT name, id_number_hash, id_number_cipher "
            "FROM insured_people ORDER BY id"))
        assert len(rows) == 3, rows
        expected = {"甲": RAW_MAIN, "乙": RAW_SECOND}
        backfilled = 0
        for name, digest, cipher in rows:
            raw = expected.get(name)
            if raw is None:                       # 丙·无证件号
                assert not digest and not cipher, "无证件号行不得被回填"
                continue
            assert digest == id_hash(raw), (name, digest)
            assert id_decrypt(cipher) == raw.upper(), name
            backfilled += 1
        assert backfilled == 2, rows

        decl_cols = {r[1] for r in conn.execute(
            "PRAGMA table_info(openapi_declaration_items)")}
        assert "id_number_masked" in decl_cols and "id_number" not in decl_cols, \
            f"story-p3b：申报快照列必须改名为 id_number_masked，实际 {sorted(decl_cols)}"
        decl = dict(conn.execute(
            "SELECT name, id_number_masked FROM openapi_declaration_items"))
        assert decl["申报存量"] == mask_id_number_openapi(RAW_DECL), decl
        assert RAW_DECL not in decl["申报存量"], "申报快照不得残留全号"
        assert decl["申报空号"] == "", decl
    print("  AC1/p3b 迁移：回填 → DROP 明文列 + 申报快照脱敏改名 ok")

    # occupation-class-unification §D7：规范化规则在真实 upgrade 上逐行可验。
    # （生产 PostgreSQL 的那次带数据执行是 AC16，记录在 handoff 文档里；这里
    #  证明的是迁移本身的数据语义，不是 PG 兼容性。）
    with sqlite3.connect(mig_db) as conn:
        people = dict(conn.execute("SELECT name, occupation_class FROM insured_people"))
        assert people["甲"] == "1-3类", people          # 历史遗留值 → 最低档
        assert people["乙"] == "待定", people            # NULL → 未定级
        assert people["丙·无证件号"] == "待定", people   # '' → 未定级
        positions = [r[0] for r in conn.execute(
            "SELECT occupation_class FROM work_positions ORDER BY id")]
        assert positions == ["1-3类", "待定", "待定", "待定", "待定", "5类"], positions
        tiers = [r[0] for r in conn.execute(
            "SELECT occupation_class FROM plan_tiers ORDER BY id")]
        assert tiers == ["1-3类", "4类"], tiers
        for table in ("insured_people", "work_positions", "plan_tiers"):
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone()[0]
            assert "occupation_class IN (" in ddl, (table, ddl)
    print("  occupation-class-unification 迁移：三张表规范化 + CHECK 落地 ok")


# ------------------------------------------------------- AC2 写路径双写

def _assert_triple(session, person, raw):
    """写路径落库核对。story-p3b 后只剩两个落库列（hash + cipher）。

    名字留作 _assert_triple 是因为对外行为仍是「三处一致」，但第三处
    （明文）已经不在数据库里了：person.id_number 现在走描述符 →
    decrypted_id_number()，断言的语义从「明文列保留」变成「密文解得回
    明文」。顺手钉住明文列确实不存在——否则这条断言会被双写悄悄满足。
    """
    from backend.core.id_number import id_decrypt, id_hash
    session.refresh(person)
    assert "id_number" not in person.__table__.columns, \
        "story-p3b：insured_people 不得再有明文 id_number 列"
    assert person.id_number_hash == id_hash(raw), \
        f"hash 不一致：{person.id_number_hash}"
    assert person.id_number_cipher and id_decrypt(person.id_number_cipher) == raw, \
        "cipher 必须可解密回明文"
    assert person.id_number == raw, "描述符读出的明文必须等于原值（由密文解出）"


def test_dual_write_paths(session, admin, ids):
    """AC2：新增 / 改证件号 / 批量添加 / 开放平台申报落库，三处一致。"""
    from backend.models import InsuredPerson
    from backend.routers.insured import add_person, bulk_add_people, update_person
    from backend.schemas import BulkPersonIn, BulkPersonRow, PersonIn, PersonUpdate
    from sqlalchemy import select

    created = add_person(
        PersonIn(enterprise_id=ids["ent_a"], name="双写甲", phone="13800000001",
                 id_number=RAW_MAIN, enroll=False),
        user=admin, session=session)
    person = session.get(InsuredPerson, created["id"])
    _assert_triple(session, person, RAW_MAIN)
    ids["person_main"] = person.id

    old_hash = person.id_number_hash
    update_person(person.id, PersonUpdate(id_number=RAW_SECOND),
                  user=admin, session=session)
    _assert_triple(session, person, RAW_SECOND)
    assert person.id_number_hash != old_hash, "改证件号后 hash 必须更新"
    update_person(person.id, PersonUpdate(id_number=RAW_MAIN),
                  user=admin, session=session)
    _assert_triple(session, person, RAW_MAIN)

    out = bulk_add_people(
        BulkPersonIn(enterprise_id=ids["ent_a"], position_id=ids["pos_a"],
                     rows=[BulkPersonRow(name="双写乙", id_number=RAW_BULK,
                                         phone="")]),
        user=admin, session=session)
    assert out["ok"], out
    bulk_person = session.get(InsuredPerson, out["ids"][0])
    _assert_triple(session, bulk_person, RAW_BULK)
    ids["person_bulk"] = bulk_person.id
    print("  AC2 管理端写路径（新增/改号/批量）双写 ok")


def test_openapi_declaration_dual_write(app, session, ids):
    """AC2（开放平台落库路径）+ AC3（申报查重走 hash）。"""
    from backend.models import InsuredPerson
    from sqlalchemy import select

    key = ids["key_decl"]
    body = json.dumps({"items": [{"name": "申报丙", "id_number": RAW_DECL,
                                  "phone": "13800000002",
                                  "external_person_id": "EXT-P3-1"}]},
                      ensure_ascii=False).encode()
    (status, payload, _), _ = signed_call(
        app, key["secret"], key["key_id"], "POST", "/openapi/v1/enrollments",
        body=body, extra_headers={"Idempotency-Key": "p3-decl-1"})
    assert status == 200, payload
    session.expire_all()
    person = session.scalar(select(InsuredPerson).where(
        InsuredPerson.name == "申报丙"))
    assert person is not None
    _assert_triple(session, person, RAW_DECL)

    # 重复在保查重必须命中（hash 等值查询）：同证件号再次申报 → 受理即拒。
    body2 = json.dumps({"items": [{"name": "申报丙", "id_number": RAW_DECL,
                                   "phone": ""}]}, ensure_ascii=False).encode()
    (status, payload, _), _ = signed_call(
        app, key["secret"], key["key_id"], "POST", "/openapi/v1/enrollments",
        body=body2, extra_headers={"Idempotency-Key": "p3-decl-2"})
    assert status == 200, payload
    (status, detail, _), _ = signed_call(
        app, key["secret"], key["key_id"], "GET",
        f"/openapi/v1/declarations/{payload['data']['declaration_id']}")
    assert status == 200, detail
    item = detail["data"]["items"][0]
    assert item["status"] == "rejected" and "已在保" in item["reason"], item
    assert RAW_DECL not in json.dumps(detail, ensure_ascii=False), \
        "申报明细不得出现明文证件号"

    # story-p3b：申报快照列本身也不得存全号——它的唯一消费者本来就脱敏
    # 输出，存全号从第一天起就是纯负担。写入闸门见 services/openapi/
    # declarations.py 的 _masked_id()。
    from backend.models import OpenApiDeclarationItem
    snapshots = [row.id_number_masked for row in
                 session.scalars(select(OpenApiDeclarationItem))]
    assert snapshots, "申报快照必须有行，否则下面的断言是空转"
    for snap in snapshots:
        assert snap not in ALL_RAW, f"申报快照列残留全号：{snap}"
        if snap:
            assert "*" in snap, f"申报快照列必须是脱敏态：{snap}"
    print("  AC2/AC3 开放平台申报落库双写 + hash 查重 + 快照脱敏 ok")


# ------------------------------------ story-p3b：无回退读 + 回填幂等

def test_no_plaintext_fallback_on_empty_cipher(session):
    """story-p3b：密文空就是读不出来——明文回退通道随明文列一起删除了。

    P3 时期这里断言的是「密文空 → 回退读明文列」（AC10 观察期回滚通道）。
    p3b 把那条通道关掉了，所以这条用例的期望整个翻转：密文空/密文坏都
    只能返回空串，而且**不许抛异常**——批量导出路径上一行坏数据不能把
    整个请求打挂（解密失败另有 logger.error 告警，见 models/insured.py）。
    """
    from backend.models import InsuredPerson
    from sqlalchemy import select

    session.connection().exec_driver_sql(
        "INSERT INTO insured_people (enterprise_id, name, phone, "
        "id_number_hash, id_number_cipher, occupation, occupation_class, "
        "status, insurer_flag_reason, created_at) "
        "VALUES (1, '密文缺失', '', '', '', '', '1-3类', 'draft', '', "
        "CURRENT_TIMESTAMP)")
    session.commit()
    orphan = session.scalar(select(InsuredPerson).where(
        InsuredPerson.name == "密文缺失"))
    assert orphan.id_number_cipher in ("", None)
    assert orphan.decrypted_id_number() == "", "密文空必须返回空串（已无明文回退）"
    assert orphan.id_number == "", "描述符读也不得凭空变出明文"

    # 密文损坏（错钥/截断/手工改库）同样降级为空串，不得异常中断导出。
    session.connection().exec_driver_sql(
        "UPDATE insured_people SET id_number_cipher='not-a-valid-token' "
        "WHERE id=?", (orphan.id,))
    session.commit()
    session.expire_all()
    assert orphan.decrypted_id_number() == "", "坏密文必须降级为空串而不是异常"
    print("  p3b 密文空/坏密文 → 空串，无明文回退 ok")


def test_backfill_idempotent_on_legacy_schema(folder):
    """AC1 回填幂等——在**存量形态**（仍有明文列）的库上验证。

    p3b 之后主库已经没有明文列了，回填只在两处跑：Alembic 迁移删列之前，
    以及启动桥升级旧本地 SQLite 时。所以这条用例自建一个 p3 形态的库：
    第一次必须回填出行数，重跑必须 0 行——不幂等的话迁移重试会投毒
    （幂等判据只看列非空，换对密钥重跑为 0 行，不可自愈）。
    """
    from backend.core.id_number import id_decrypt, id_hash
    from backend.core.migrations import backfill_insured_id_numbers
    from sqlalchemy import create_engine, text

    engine = create_engine(f"sqlite:///{Path(folder) / 'legacy-backfill.db'}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE insured_people ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, name VARCHAR(80),"
                "id_number VARCHAR(40) DEFAULT '',"
                "id_number_hash VARCHAR(64) DEFAULT '',"
                "id_number_cipher TEXT DEFAULT '')")
            conn.exec_driver_sql(
                "INSERT INTO insured_people (name, id_number) "
                "VALUES ('存量明文', ?)", (RAW_LEGACY,))
            conn.exec_driver_sql(
                "INSERT INTO insured_people (name, id_number) VALUES ('无号', '')")

        with engine.begin() as conn:
            first = backfill_insured_id_numbers(conn)
            assert first == 1, f"回填必须处理存量行，got {first}"
            digest, cipher = conn.execute(text(
                "SELECT id_number_hash, id_number_cipher FROM insured_people "
                "WHERE name='存量明文'")).one()
            assert digest == id_hash(RAW_LEGACY), digest
            assert id_decrypt(cipher) == RAW_LEGACY.upper()
            empty = conn.execute(text(
                "SELECT id_number_hash, id_number_cipher FROM insured_people "
                "WHERE name='无号'")).one()
            assert not empty[0] and not empty[1], "无证件号行不得被回填"

        with engine.begin() as conn:
            second = backfill_insured_id_numbers(conn)
            assert second == 0, f"回填必须幂等（重跑 0 行），got {second}"
    finally:
        engine.dispose()
    print("  AC1 回填幂等（存量明文列形态）ok")


def test_hash_lookup_paths(session):
    """AC3：姓名-证件号一致性查重走 hash 等值。"""
    from backend.routers.insured import _assert_id_number_matches_name
    from fastapi import HTTPException

    _assert_id_number_matches_name(session, RAW_MAIN, "双写甲")  # 同名放行
    try:
        _assert_id_number_matches_name(session, RAW_MAIN, "假名字")
        raise AssertionError("同证件号不同名必须 409")
    except HTTPException as exc:
        assert exc.status_code == 409, exc.status_code
        _collect_error({"detail": exc.detail})
        assert RAW_MAIN not in exc.detail, "错误信息不得出现明文证件号"
    print("  AC3 hash 查重路径 ok")


def _code_only(path: Path) -> str:
    r"""去掉注释与字符串字面量后的源码文本（token 串联，不含空白）。

    story-p3b 起必须这么扫：models/insured.py 的描述符本身要在 docstring
    和报错提示里**写出** `InsuredPerson.id_number ==` 这个写法（告诉后人
    它为什么会抛 TypeError、该换成什么），纯正则扫原文会把这段解释当成
    违例。于其把整个文件加白名单（白名单会连带放过文件里真正的违例），
    不如把注释和字符串剥掉再扫，扫的就只剩真代码。

    token 之间不插空格：这样 `a . b ==` 会还原成 `a.b==`，下面的
    `\s*` 正则照旧匹配；剥不动（语法错）的文件退回原文，宁可误报。
    """
    import io
    import tokenize
    text = path.read_text(encoding="utf-8")
    try:
        pieces = [
            tok.string for tok in
            tokenize.generate_tokens(io.StringIO(text).readline)
            if tok.type not in (tokenize.STRING, tokenize.COMMENT)
        ]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return text
    return "".join(pieces)


def test_no_plaintext_equality_queries():
    """AC3 静态扫描：backend 源码不再有明文列等值查询 / LIKE 检索。

    review-p3 m5：正则面放宽，连带抓 in_/startswith/反向比较。
    story-p3b：扫描对象改为剥掉注释/字符串后的源码（见 _code_only）。
    """
    patterns = [
        (r"InsuredPerson\.id_number\s*==", "InsuredPerson.id_number =="),
        (r"==\s*InsuredPerson\.id_number\b", "== InsuredPerson.id_number（反向比较）"),
        (r"InsuredPerson\.id_number\.like", "InsuredPerson.id_number.like"),
        (r"InsuredPerson\.id_number\.ilike", "InsuredPerson.id_number.ilike"),
        (r"InsuredPerson\.id_number\.in_\(", "InsuredPerson.id_number.in_()"),
        (r"InsuredPerson\.id_number\.startswith", "InsuredPerson.id_number.startswith"),
        (r"InsuredPerson\.id_number\.contains", "InsuredPerson.id_number.contains"),
    ]
    offenders = []
    scanned = 0
    for path in (ROOT / "backend").rglob("*.py"):
        code = _code_only(path)
        scanned += 1
        for pattern, label in patterns:
            if re.search(pattern, code):
                offenders.append(f"{path}: {label}")
    assert scanned > 50, f"扫描面可疑地小（{scanned} 个文件），正则等于空转"
    assert not offenders, offenders

    # 自检：剥离逻辑不能把真代码一起剥掉，否则这条扫描会永远绿。
    probe = "x = InsuredPerson.id_number == 1  # InsuredPerson.id_number.like"
    tmp = Path(tempfile.mkdtemp(prefix="p3b-scan-")) / "probe.py"
    tmp.write_text(probe, encoding="utf-8")
    stripped = _code_only(tmp)
    assert re.search(patterns[0][0], stripped), stripped
    assert not re.search(patterns[2][0], stripped), "注释应被剥掉"
    print("  AC3 静态扫描（无明文等值/子串/集合查询，已剥注释/字符串）ok")


# ------------------------------------------- story-p3b：明文列下线回归锚点

def test_p3b_plaintext_column_gone_and_guarded(session, ids):
    """story-p3b：明文列既不在库里、也不在 ORM 里，老查询写法必须**炸**。

    为什么单独立一条：删列之后，`InsuredPerson.id_number == x` 这种过去
    完全合法的写法如果只退化成一次普通属性比较，它会**静默**求值成
    False——SQL 不报错，只是查不到任何人。那意味着证件号查重失效（重复
    参保）、姓名一致性校验被绕过，而且全程没有一条错误日志。静默失效比
    报错危险得多，所以描述符上每一种查询式操作都必须显式 TypeError。

    同时钉住写入面：`InsuredPerson(id_number=...)` 这种构造器关键字（既有
    5 条写路径里有两处是 `InsuredPerson(**payload)` 整体展开）必须照旧
    可用，并且当场算出 hash + cipher——否则就成了「证件号没存上」的静默
    数据丢失。
    """
    from backend.core.id_number import id_decrypt, id_hash
    from backend.models import InsuredPerson
    from sqlalchemy import select

    # 1) ORM 层与数据库层都没有明文列。
    orm_cols = set(InsuredPerson.__table__.columns.keys())
    assert "id_number" not in orm_cols, orm_cols
    assert {"id_number_hash", "id_number_cipher"} <= orm_cols, orm_cols
    db_cols = {r[1] for r in session.connection().exec_driver_sql(
        "PRAGMA table_info(insured_people)")}
    assert "id_number" not in db_cols, f"库里仍有明文列：{sorted(db_cols)}"

    # 2) INSERT/UPDATE 语句里不可能出现明文列（拖 SQL 日志也拿不到全号）。
    insert_sql = str(InsuredPerson.__table__.insert())
    assert '"id_number"' not in insert_sql and " id_number," not in insert_sql, \
        insert_sql

    # 3) 老查询写法一律显式报错，而不是静默 False。
    for label, call in (
        ("==", lambda: InsuredPerson.id_number == RAW_MAIN),
        ("!=", lambda: InsuredPerson.id_number != RAW_MAIN),
        ("like", lambda: InsuredPerson.id_number.like(f"%{RAW_MAIN}%")),
        ("ilike", lambda: InsuredPerson.id_number.ilike(f"%{RAW_MAIN}%")),
        ("in_", lambda: InsuredPerson.id_number.in_([RAW_MAIN])),
        ("startswith", lambda: InsuredPerson.id_number.startswith(RAW_MAIN[:6])),
        ("contains", lambda: InsuredPerson.id_number.contains(RAW_MAIN[6:])),
    ):
        try:
            call()
        except TypeError as exc:
            assert "id_number_hash" in str(exc), (label, str(exc))
        else:
            raise AssertionError(
                f"InsuredPerson.id_number {label} 必须 TypeError，"
                "否则查询会静默失效（查不到人却不报错）")

    # 4) 写入面：构造器关键字 + setattr 两种写法都要算出派生列。
    probe = InsuredPerson(enterprise_id=ids["ent_a"], name="p3b 构造器",
                          phone="", id_number=RAW_SECOND)
    assert probe.id_number_hash == id_hash(RAW_SECOND)
    assert id_decrypt(probe.id_number_cipher) == RAW_SECOND
    assert probe.id_number == RAW_SECOND
    setattr(probe, "id_number", RAW_BULK)
    assert probe.id_number_hash == id_hash(RAW_BULK)
    assert id_decrypt(probe.id_number_cipher) == RAW_BULK
    probe.id_number = ""        # 清空要连带清掉两个派生列
    assert probe.id_number_hash == "" and probe.id_number_cipher == ""

    # 5) 替代写法（hash 等值）必须真的能查到人。
    main = session.scalar(select(InsuredPerson).where(
        InsuredPerson.id_number_hash == id_hash(RAW_MAIN)))
    assert main is not None and main.id == ids["person_main"], main
    print("  p3b 明文列下线 + 老查询写法显式报错 + 写入面不变 ok")


def test_backfill_refuses_dev_key_on_non_sqlite():
    """review-p3 B2：非 SQLite 库 + 开发缺省密钥 → 回填入口必须 raise。

    错钥写满 hash/cipher 后，幂等判据只看非空、换对密钥重跑为 0 行，
    投毒不可自愈，所以必须在动库前拦住。用假 dialect 钩子模拟 PG 连接；
    守卫应在执行任何 SQL 之前抛出（假连接没有可用的 execute）。
    """
    from backend.core import config
    from backend.core.migrations import backfill_insured_id_numbers

    class _FakeDialect:
        name = "postgresql"

    class _FakePgConnection:
        dialect = _FakeDialect()

        def execute(self, *args, **kwargs):  # 守卫失效才会走到这里
            raise AssertionError("守卫必须在执行任何 SQL 之前 raise")

    original_key = config.ID_ENCRYPTION_KEY
    try:
        config.ID_ENCRYPTION_KEY = config._DEV_ID_KEY
        try:
            backfill_insured_id_numbers(_FakePgConnection())
            raise AssertionError("开发缺省密钥 + 非 SQLite 库必须拒绝回填")
        except RuntimeError as exc:
            assert "ID_ENCRYPTION_KEY" in str(exc), exc
        # 换成正式密钥后守卫放行（假连接随即在首个 SQL 处断言到达查询阶段）。
        config.ID_ENCRYPTION_KEY = "prod-like-key-for-guard-test-000000000000000"
        try:
            backfill_insured_id_numbers(_FakePgConnection())
            raise AssertionError("放行后应继续执行到 SQL")
        except AssertionError as exc:
            assert "守卫必须在执行任何 SQL 之前 raise" in str(exc), exc
    finally:
        config.ID_ENCRYPTION_KEY = original_key
    print("  B2 回填密钥守卫（非 SQLite + 开发缺省密钥 → raise）ok")


# -------------------------------------------------- AC4/AC5 导出脱敏与审计

def test_export_masking_and_plaintext_audit(session, admin, enterprise_user, ids):
    from backend.core.id_number import mask_id_number
    from backend.models import AuditLog
    from backend.routers.insured import insured_export
    from fastapi import HTTPException
    from sqlalchemy import func, select

    id_param = f"{ids['person_main']},{ids['person_bulk']}"

    # 默认（admin）：脱敏
    data = drain(insured_export(ids=id_param, user=admin, session=session))
    cells = xlsx_cells(data)
    flat = json.dumps(cells, ensure_ascii=False, default=str)
    assert mask_id_number(RAW_MAIN) in flat, cells[:3]
    for raw in ALL_RAW:
        assert raw not in flat, "默认导出不得包含明文证件号"

    # 企业端默认：脱敏；企业端明文参数：403
    data = drain(insured_export(ids=id_param, user=enterprise_user,
                                session=session))
    flat = json.dumps(xlsx_cells(data), ensure_ascii=False, default=str)
    for raw in ALL_RAW:
        assert raw not in flat, "企业端导出不得包含明文证件号"
    try:
        insured_export(ids=id_param, plaintext=True,
                       user=enterprise_user, session=session)
        raise AssertionError("企业端明文导出必须 403")
    except HTTPException as exc:
        assert exc.status_code == 403, exc.status_code
        _collect_error({"detail": exc.detail})

    # admin + plaintext=true：出明文，且每次落一条审计
    before = session.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "export_plaintext"))
    data = drain(insured_export(ids=id_param, plaintext=True,
                                user=admin, session=session))
    flat = json.dumps(xlsx_cells(data), ensure_ascii=False, default=str)
    assert RAW_MAIN in flat and RAW_BULK in flat, "admin 明文导出必须出明文"
    after = session.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "export_plaintext"))
    assert after == before + 1, "明文导出必须每请求一条审计"
    row = session.scalar(select(AuditLog).where(
        AuditLog.action == "export_plaintext").order_by(AuditLog.id.desc()))
    assert row.user_id == admin.id
    for raw in ALL_RAW:
        assert raw not in (row.detail or "") and raw not in (row.object_id or ""), \
            "审计行本身不得记录明文证件号"
    print("  AC4/AC5 insured 导出默认脱敏 + admin 明文参数 + 审计 ok")


def test_enrollment_and_policy_export_masked(session, admin, enterprise_user, ids):
    from backend.core.id_number import mask_id_number
    from backend.models import AuditLog
    from backend.routers.enrollment import enrollment_export
    from backend.routers.reports import export_policy
    from fastapi import HTTPException
    from sqlalchemy import func, select

    body = drain(enrollment_export(kind="enrollment", date_value="",
                                   plan_id=None, user=admin, session=session))
    text = body.decode("utf-8-sig")
    for raw in ALL_RAW:
        assert raw not in text, "enrollment 导出不得包含明文"
    assert mask_id_number(RAW_BULK) in text, text[:400]

    # 保单导出：默认脱敏；admin 明文参数出明文 + 审计；企业端明文 403。
    data = drain(export_policy(ids["policy_id"], user=admin, session=session))
    flat = json.dumps(xlsx_cells(data), ensure_ascii=False, default=str)
    assert mask_id_number(RAW_POLICY) in flat
    for raw in ALL_RAW:
        assert raw not in flat, "保单导出默认不得包含明文"

    before = session.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "export_plaintext"))
    data = drain(export_policy(ids["policy_id"], plaintext=True,
                               user=admin, session=session))
    flat = json.dumps(xlsx_cells(data), ensure_ascii=False, default=str)
    assert RAW_POLICY in flat, "admin 保单明文导出必须出明文"
    after = session.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "export_plaintext"))
    assert after == before + 1

    try:
        export_policy(ids["policy_id"], plaintext=True,
                      user=enterprise_user, session=session)
        raise AssertionError("企业端保单明文导出必须 403")
    except HTTPException as exc:
        assert exc.status_code == 403, exc.status_code
        _collect_error({"detail": exc.detail})
    print("  AC4/AC5 enrollment/policy 导出脱敏 + 明文参数审计 ok")


# ------------------------------------------------ AC6 sensitive 走密文解密

def test_sensitive_read_from_cipher(app, session, ids):
    """AC6 + story-p3b：sensitive 读的明文**只能**来自密文解密。

    P3 时期这条用例靠「清空明文列后还能读到全号」来证明。p3b 之后明文列
    整个不存在了，证明方式改成结构性的：先钉住表里没有明文列（库里没有
    第二个号源），再断言 sensitive 读仍得全号、普通读得脱敏。
    """
    from backend.models import InsuredPerson

    assert "id_number" not in InsuredPerson.__table__.columns, \
        "story-p3b：明文列必须已删除，否则本用例证明不了明文来自密文"
    person = session.get(InsuredPerson, ids["person_main"])
    session.expire_all()

    key = ids["key_sens"]
    (status, payload, _), _ = signed_call(
        app, key["secret"], key["key_id"], "GET",
        f"/openapi/v1/insured-persons/{person.id}")
    assert status == 200, payload
    assert payload["data"]["id_number"] == RAW_MAIN, \
        f"sensitive 读必须从密文解密：{payload['data']['id_number']}"

    key_read = ids["key_read"]
    (status, payload, _), _ = signed_call(
        app, key_read["secret"], key_read["key_id"], "GET",
        f"/openapi/v1/insured-persons/{person.id}")
    assert status == 200, payload
    masked = payload["data"]["id_number"]
    assert masked == f"{RAW_MAIN[:3]}{'*' * 11}{RAW_MAIN[-4:]}", masked

    # 管理端展示读走同一个解密 getter（唯一号源）。
    assert person.decrypted_id_number() == RAW_MAIN
    print("  AC6 insured:read_sensitive 明文来自密文列（已无明文列）ok")


# ---------------------------------------------------------- AC7 密钥轮换

def test_rotation_grace_and_expiry(app, session, admin, ids):
    from backend.models import AuditLog, OpenApiClient
    from backend.routers.openapi_admin import (
        list_openapi_clients, rotate_openapi_client,
    )
    from sqlalchemy import select

    issued = _issue(session, admin, enterprise_id=ids["ent_a"],
                    name="轮换用", scopes=["probe:read"], env="prod")
    key_id, old_secret = issued["key_id"], issued["secret"]
    status, _ = _ping(app, key_id, old_secret)
    assert status == 200

    rotated = rotate_openapi_client(issued["id"], user=admin, session=session)
    new_secret = rotated["secret"]
    assert new_secret and new_secret != old_secret
    assert rotated["key_id"] == key_id and rotated["rotated_at"], rotated

    # 审计落账且不含 secret
    row = session.scalar(select(AuditLog).where(
        AuditLog.action == "openapi_client_rotate").order_by(AuditLog.id.desc()))
    assert row is not None and new_secret not in (row.detail or ""), row

    # 列表/详情永不回 secret
    rows = list_openapi_clients(enterprise_id=ids["ent_a"], user=admin,
                                session=session)
    flat = json.dumps(rows, ensure_ascii=False, default=str)
    assert new_secret not in flat and old_secret not in flat

    # 宽限期内：新旧都可验签
    status, _ = _ping(app, key_id, new_secret)
    assert status == 200, "新 secret 必须立即生效"
    status, _ = _ping(app, key_id, old_secret)
    assert status == 200, "旧 secret 宽限期内必须可用"

    # 超过 7 天：旧 secret 废止（40100），新 secret 不受影响
    client = session.get(OpenApiClient, issued["id"])
    client.rotated_at = datetime.now(timezone.utc) - timedelta(days=7, hours=1)
    session.commit()
    status, payload = _ping(app, key_id, old_secret)
    assert status == 401 and payload["code"] == 40100, payload
    _collect_error(payload)
    status, _ = _ping(app, key_id, new_secret)
    assert status == 200

    # 再次轮换：上上任 secret 立即失效（secondary 槽被顶掉）
    rotated2 = rotate_openapi_client(issued["id"], user=admin, session=session)
    status, _ = _ping(app, key_id, rotated2["secret"])
    assert status == 200
    status, _ = _ping(app, key_id, new_secret)
    assert status == 200, "刚被轮换下的 secret 在宽限期内可用"
    status, payload = _ping(app, key_id, old_secret)
    assert status == 401, "更早的 secret 必须已废止"
    _collect_error(payload)
    print("  AC7 轮换 7 天双活 + 超期废止 + 审计 ok")


# ------------------------------------------------------- 红线：出口搜明文

def test_no_plaintext_in_any_exit(session):
    """全文搜索所有出口存储：请求日志、审计、webhook 事件体、申报拒绝
    原因、导出任务参数/错误，以及运行期间收集的错误响应文本。"""
    from backend.models import (
        AuditLog, ExportTask, OpenApiDeclarationItem, OpenApiRequestLog,
        OpenApiWebhookDelivery,
    )
    from sqlalchemy import select

    corpus: list[str] = []
    for log in session.scalars(select(OpenApiRequestLog)):
        corpus.append(f"{log.method} {log.path} {log.ip} {log.key_id}")
    for row in session.scalars(select(AuditLog)):
        corpus.append(f"{row.action} {row.object_type} {row.object_id} {row.detail}")
    for d in session.scalars(select(OpenApiWebhookDelivery)):
        corpus.append(f"{d.event_type} {d.payload} {d.last_error}")
    for item in session.scalars(select(OpenApiDeclarationItem)):
        corpus.append(item.reason or "")
    for task in session.scalars(select(ExportTask)):
        corpus.append(f"{task.params_json} {task.error}")
    corpus.extend(_error_texts)

    text = "\n".join(corpus)
    for raw in ALL_RAW:
        assert raw not in text, f"出口存储泄漏明文证件号：{raw}"
    print("  红线：日志/审计/事件/错误全文无明文证件号 ok")


# ------------------------------------------------------------------------ run

def run():
    with tempfile.TemporaryDirectory(prefix="xbb-openapi-compliance-") as folder:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(folder) / 'test.db'}"
        os.environ["ADMIN_PASSWORD"] = "admin123"
        os.environ["ENTERPRISE_PASSWORD"] = "enterprise123"
        os.environ["OPENAPI_RATE_LIMIT_PER_SEC"] = "100000"

        from sqlalchemy import select

        from backend.app import app, startup
        from backend.core.db import SessionLocal
        from backend.models import (
            Enterprise, InsurancePlan, InsuredPerson, Policy, PolicyMember,
            User, WorkPosition,
        )

        startup()

        with SessionLocal() as session:
            admin = session.scalar(select(User).where(User.username == "admin"))
            enterprise_user = session.scalar(
                select(User).where(User.username == "enterprise"))
            ent_a = session.scalar(select(Enterprise))
            ent_a.usage_balance = 10000.0
            pos_a = WorkPosition(enterprise_id=ent_a.id, name="理货员",
                                 occupation_class="1-3类", status="approved")
            session.add(pos_a)
            session.flush()
            ids = {"ent_a": ent_a.id, "pos_a": pos_a.id}

            # 保单导出用fixture：plan + policy + member + 在保人员
            plan = InsurancePlan(name="合规测试产品", insurer="合规保司",
                                 price=100.0, commission_rate=0.1)
            session.add(plan)
            session.flush()
            policy = Policy(policy_no="P3-COMPLIANCE-1", enterprise_id=ent_a.id,
                            plan_id=plan.id, status="active")
            p_policy = InsuredPerson(enterprise_id=ent_a.id, name="保单人员",
                                     phone="", id_number=RAW_POLICY,
                                     status="active")
            session.add_all([policy, p_policy])
            session.flush()
            session.add(PolicyMember(policy_id=policy.id, person_id=p_policy.id,
                                     status="active"))
            session.commit()
            ids["policy_id"] = policy.id

            ids["key_read"] = _issue(session, admin, enterprise_id=ent_a.id,
                                     name="只读", scopes=["insured:read"],
                                     env="prod")
            ids["key_sens"] = _issue(
                session, admin, enterprise_id=ent_a.id, name="敏感读",
                scopes=["insured:read", "insured:read_sensitive"], env="prod")
            ids["key_decl"] = _issue(session, admin, enterprise_id=ent_a.id,
                                     name="申报", scopes=["declaration:write"],
                                     env="prod")

            test_dual_write_paths(session, admin, ids)
            test_openapi_declaration_dual_write(app, session, ids)
            test_no_plaintext_fallback_on_empty_cipher(session)
            test_backfill_idempotent_on_legacy_schema(folder)
            test_hash_lookup_paths(session)
            test_no_plaintext_equality_queries()
            test_p3b_plaintext_column_gone_and_guarded(session, ids)
            test_backfill_refuses_dev_key_on_non_sqlite()
            test_export_masking_and_plaintext_audit(
                session, admin, enterprise_user, ids)
            test_enrollment_and_policy_export_masked(
                session, admin, enterprise_user, ids)
            test_sensitive_read_from_cipher(app, session, ids)
            test_rotation_grace_and_expiry(app, session, admin, ids)
            test_no_plaintext_in_any_exit(session)

        test_migration_on_isolated_sqlite(folder)

    print("openapi compliance smoke passed")


if __name__ == "__main__":
    run()
