"""story-p3b: drop plaintext insured_people.id_number, mask declaration snapshot

Revision ID: a3c7e1b9d402
Revises: e5f8a1c3d7b2
Create Date: 2026-12-01 00:00:00.000000

P3 加密落地的最后一步：把明文证件号从库里彻底拿掉。

P3（e5f8a1c3d7b2）建立了 hash + cipher 双写，但**明文列保留**作为观察期
回滚通道——这意味着加密实际上没有生效：任何拿到数据库的人（备份、只读
从库、SQL 注入、运维误操作）依然能一次性拖走全部身份证号。本迁移收口。

两件事：

1. `insured_people.id_number`（明文列）DROP。
   删之前**先回填再校验**：先跑一次幂等回填把存量明文搬进 cipher，然后
   逐行核对「明文非空但 cipher 为空」的行数必须为 0，不为 0 直接 abort
   并报出行数——宁可迁移失败，也不能把读不回来的证件号删掉。

2. `openapi_declaration_items.id_number`（申报快照）→ 改名
   `id_number_masked`，并把存量值就地脱敏成前 3 后 4（110***********1234）。
   这一列的唯一消费者是 serialize_declaration_item()，它本来就对外脱敏输出，
   所以存全号从第一天起就是纯负担。改名是为了让这个不变量写在列名上，
   避免未来有人又往里塞全号。

降级（downgrade）语义，务必读清：
- insured_people 的明文**可以**完整还原——从 cipher 解密回填，所以这一半
  是真正可逆的（前提：ID_ENCRYPTION_KEY 与加密时一致）。
- 申报快照的全号**不可还原**——脱敏是单向的。downgrade 只把列名改回
  id_number，值保持脱敏态。这是有意的：那一列本来就不该存全号。

运维注意：执行本迁移（upgrade 或 downgrade）必须带正式
`ID_ENCRYPTION_KEY`，否则回填/校验的加解密会失败。与 P3 一致，
backfill 入口在非 SQLite 库上检测到开发缺省密钥会直接 RuntimeError。
无布尔列（见 CLAUDE.md 的 server_default=text("1") 前车之鉴）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3c7e1b9d402'
down_revision: Union[str, Sequence[str], None] = 'e5f8a1c3d7b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_BATCH = 500


def _mask_openapi(value: str) -> str:
    """与 services/openapi/serializers.mask_id_number_openapi 同口径（前 3 后 4）。

    迁移里刻意复制而不 import：迁移必须能在未来任意版本的代码上重放，
    import 应用层函数会让它随业务代码漂移而改变历史行为。
    """
    raw = (value or "").strip().upper()
    if not raw:
        return ""
    if len(raw) < 8:
        return "*" * len(raw)
    return f'{raw[:3]}{"*" * (len(raw) - 7)}{raw[-4:]}'


def upgrade() -> None:
    """Upgrade schema."""
    from backend.core.migrations import backfill_insured_id_numbers

    conn = op.get_bind()

    # --- 1a. 回填兜底：把还没进 cipher 的存量明文搬进去（幂等）---
    backfill_insured_id_numbers(conn)

    # --- 1b. 删前校验：绝不删掉读不回来的数据 ---
    orphan = conn.execute(sa.text(
        "SELECT count(*) FROM insured_people "
        "WHERE id_number IS NOT NULL AND TRIM(id_number) != '' "
        "AND (id_number_cipher IS NULL OR TRIM(id_number_cipher) = '')"
    )).scalar() or 0
    if orphan:
        raise RuntimeError(
            f"story-p3b 中止：insured_people 有 {orphan} 行明文非空但 cipher 为空，"
            "删除明文列会永久丢失这些证件号。请先确认 ID_ENCRYPTION_KEY 正确"
            "并成功执行回填（backfill_insured_id_numbers），再重跑本迁移。")

    # --- 2. 申报快照就地脱敏 + 改名 ---
    while True:
        rows = conn.execute(sa.text(
            "SELECT id, id_number FROM openapi_declaration_items "
            "WHERE id_number IS NOT NULL AND TRIM(id_number) != '' "
            "AND id_number NOT LIKE '%*%' "
            "ORDER BY id LIMIT :n"), {"n": _BATCH}).fetchall()
        if not rows:
            break
        for row_id, raw in rows:
            conn.execute(sa.text(
                "UPDATE openapi_declaration_items SET id_number = :v WHERE id = :i"),
                {"v": _mask_openapi(raw), "i": row_id})
    op.alter_column('openapi_declaration_items', 'id_number',
                    new_column_name='id_number_masked',
                    existing_type=sa.String(length=40),
                    existing_nullable=False,
                    existing_server_default='')

    # --- 3. 明文列下线 ---
    op.drop_column('insured_people', 'id_number')


def downgrade() -> None:
    """Downgrade schema.

    明文列从 cipher 解密还原（可逆）；申报快照只改回列名，脱敏值不还原（单向）。
    """
    from backend.core.id_number import id_decrypt

    conn = op.get_bind()

    op.add_column('insured_people',
                  sa.Column('id_number', sa.String(length=40),
                            nullable=False, server_default=''))

    last_id = 0
    while True:
        rows = conn.execute(sa.text(
            "SELECT id, id_number_cipher FROM insured_people "
            "WHERE id_number_cipher IS NOT NULL AND TRIM(id_number_cipher) != '' "
            "AND id > :last ORDER BY id LIMIT :n"),
            {"last": last_id, "n": _BATCH}).fetchall()
        if not rows:
            break
        for row_id, cipher in rows:
            last_id = row_id
            try:
                plain = id_decrypt(cipher)
            except Exception:
                # 密钥错配：留空而不是写垃圾。cipher 仍在，换对钥匙重跑即可。
                continue
            conn.execute(sa.text(
                "UPDATE insured_people SET id_number = :v WHERE id = :i"),
                {"v": plain, "i": row_id})

    op.alter_column('openapi_declaration_items', 'id_number_masked',
                    new_column_name='id_number',
                    existing_type=sa.String(length=40),
                    existing_nullable=False,
                    existing_server_default='')
