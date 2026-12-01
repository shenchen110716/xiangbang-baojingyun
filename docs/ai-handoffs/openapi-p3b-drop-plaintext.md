# openapi-p3b-drop-plaintext（story-p3b：删除明文证件号列）

- **状态**：implementation complete，**全部测试门槛绿**（含真实 PostgreSQL 16.15，详见「真实 PostgreSQL 验证」）。**尚未部署生产**，等用户对本次发布的明确授权。
- **分支**：main（本仓库工作分支），推送目标 `origin HEAD:wuyoubao-archive`
- **前置**：story-p3-compliance（Alembic `e5f8a1c3d7b2`）
- **代理**：Claude / 尤里

## 为什么要有这个 story

P3 建立了 `id_number_hash` + `id_number_cipher` 双写，但**明文列 `insured_people.id_number` 被保留**作为观察期回滚通道。结果是加密实际上没有生效：任何拿到数据库的人（备份、只读从库、SQL 注入、运维误操作）依然能一次性拖走全部身份证号。P3 把门装好了，门边却留着一扇没关的窗。p3b 关窗。

## 改了什么

### 1. Alembic 迁移（结构权威）
`backend/migrations_alembic/versions/a3c7e1b9d402_p3b_drop_plaintext_id_number.py`
- revision `a3c7e1b9d402`，down_revision `e5f8a1c3d7b2`，**单 head 已验证**（`alembic heads` → `a3c7e1b9d402 (head)`）。
- `upgrade()` 顺序：① 幂等回填（复用 P3 的 `backfill_insured_id_numbers`）→ ② **删前校验**：逐行核对「明文非空但 cipher 为空」必须为 0，不为 0 直接 `RuntimeError` 并报出行数 → ③ 申报快照批量脱敏 + 列改名 → ④ `DROP COLUMN insured_people.id_number`。
- 刻意**不写成容错**：宁可迁移失败，也不能把读不回来的证件号删掉。静默跳过一次安全清理，正是最后会留下明文的那种做法。
- `openapi_declaration_items.id_number` → **改名** `id_number_masked`，存量值就地脱敏成前 3 后 4。这一列唯一的消费者本来就对外脱敏输出，存全号从第一天起就是纯负担；改名是把不变量写在列名上，防止将来有人又往里塞全号。
- `downgrade()` 语义**不对称，务必读清**：insured 明文可从 cipher 完整还原（真可逆，前提是密钥一致）；申报快照的全号**不可还原**（脱敏单向），只改回列名。这是有意的。
- 无布尔列（规避 CLAUDE.md 里 `server_default=text("1")` 的前车之鉴）。

### 2. ORM：`id_number` 从列变成描述符
`backend/models/insured.py` 的 `_IdNumberAccessor`：
- 读 = 解密 cipher；写 = 同时算 hash + cipher（空号把两列一起清空，否则留下仍会被查重命中的孤儿 hash）。
- `== / != / like / ilike / in_ / startswith / contains` **一律抛 `TypeError`**，错误信息直接给出替代写法（`id_number_hash == id_hash(值)`）。
- 为什么要抛而不是静默失效：明文列已经不存在，`WHERE id_number = ?` 会变成一条**永远查不中**的条件。对查重来说「查不中」等于「放过重复」——比报错严重得多。让它当场炸，是这次改动里最重要的一个设计决定。
- 删掉了 P3 的 `before_insert`/`before_update` 事件监听（`_sync_id_number_crypto`）：写入逻辑收到描述符里，不再需要事件兜底。
- `decrypted_id_number()` 现在**只**读 cipher，不再回退明文列（列已不存在）；解不出返回空串 + `logger.error`。

### 3. SQLite 运行时兼容桥
`backend/core/migrations.py`：回填后 `ALTER TABLE insured_people DROP COLUMN id_number`，并 PRAGMA 守卫地给 `openapi_declaration_items` 做脱敏 + 改名。让老的本地 SQLite 库也能跟上。

### 4. Java 镜像（`java-backend/`）
Java 的 Flyway 基线从 P3 起就没跟过——`V1__baseline.sql` 里 `insured_people` 仍是明文列，**连 hash/cipher 都没有**，Mapper 却已经按 P3 之后的形状在查。这次一并补齐：

- **新增 `common/IdNumberCrypto.java`**：完整实现 Fernet（不是只做一半）。
  - `idHash` / `mask` / `maskOpenapi` 与 Python 逐字节对齐，包含 Python 那个别扭的边界（`mask` 是长度 **< 10** 才全打码，正好 10 位原样返回）。
  - `encrypt` / `decrypt` 实现 Fernet 格式：`0x80 ‖ 8字节大端时间戳 ‖ 16字节 IV ‖ AES-128-CBC/PKCS7 ‖ 32字节 HMAC-SHA256`，整体 urlsafe-base64 带填充；密钥 = `sha256(ID_ENCRYPTION_KEY)`，前 16 字节签名、后 16 字节加密。
  - 解密做定时安全的 HMAC 比较（`MessageDigest.isEqual`），并与 Python 的 `Fernet.decrypt(ttl=None)` 一致地**不**校验时间戳过期（证件号密文是长期存储，不是会话令牌）。
  - 开发缺省密钥与 Python 的 `_DEV_ID_KEY` 逐字节一致；两边不一致的话同一个号会算出不同 hash，查重会从「拦住重复」变成「放过重复」。
- **`InsuredPerson.java`**：明文字段 → `idNumberHash` + `idNumberCipher`。
  - **刻意不提供 `getIdNumber()`**：那个名字会被 Jackson 当成属性，把全号写进每个 JSON 响应（security-audit M1 修的正是这个面）。要全号必须显式写 `plainIdNumber()`，于是在 review 里看得见。
  - 删掉旧 getter 还有一个作用：让**编译器**去找出所有调用点。这一手直接挖出两个我原先没掌握的读点（`ClaimService:189`、`EnrollmentController:109`）——靠人工 grep 很可能漏掉。
  - 默认对外形态是脱敏号（`@JsonProperty("idNumber")` → `mask(...)`）；`hash`/`cipher` 两个 getter 都 `@JsonIgnore`（hash 泄露的是「谁和谁是同一个人」的等值预言机）。
- **`InsuredPersonMapper.java`**：`COLS` 换成两个派生列；3 处等值查询（`countDuplicateIdNumber` / `countByIdNumberGlobal` / `findByEnterpriseAndIdNumber`）改按 `id_number_hash`；`insert`/`update` 写两列。
- **`InsuredPersonController.java`**：4 处查重/查找调用点传 `IdNumberCrypto.idHash(...)`；原先 `!data.idNumber().equals(item.getIdNumber())` 的「证件号有没有变」改成比 hash——根本不需要解密。
- **4 处展示/导出读点**改为 `IdNumberCrypto.mask(person.plainIdNumber())`：`ClaimService:189`、`ReportsController:229`、`EnrollmentController:109`、`PolicyController:239`。Java 镜像**不**实现 Python 的 `?plaintext` 受控导出分支——镜像不该多开一个拖库口子。
- **新增 `V5__p3b_id_number_crypto.sql`**：补 P3 的两列 + 索引，再 `DROP COLUMN IF EXISTS id_number`，全部幂等。
  - ⚠️ 这条迁移**不会回填密文**（SQL 里没有 Fernet），所以它绝不能是跑在存有真实数据的库上的那一条。真实数据的唯一安全路径是 Alembic `a3c7e1b9d402`。

## 测试

### 新增回归测试（p3b 的锚）
`tests/openapi_compliance_smoke.py::test_p3b_plaintext_column_gone_and_guarded`：同时钉住 ORM 列集合、真实 DB 的 `PRAGMA table_info`、INSERT 语句文本、五种查询运算符都抛 `TypeError`、构造器双写、以及按 hash 能查回原人。

**red→green 已实测**（不是推断）：把 `backend/models/insured.py` 与 `backend/core/migrations.py` 一起回退到 p3 版本后，该测试在 ORM 列断言上失败（`plaintext column present: True`）；恢复后转绿。两个文件恢复后用 `cmp` 逐字节确认与 p3b 版本一致。
> 注意：只回退 model 不回退桥，拿到的是 `sqlite3.OperationalError`（桥在 `create_all` 之后立刻把列删了），不是 AssertionError——红检要两个文件一起退。

### 测试面的其它改动
- 删掉 `test_fallback_read_and_backfill_idempotent`（明文回退通道已不存在），换成两个：`test_no_plaintext_fallback_on_empty_cipher`（空密文 → 空串；损坏密文 → 空串且不抛）与 `test_backfill_idempotent_on_legacy_schema`（自建 p3 形状的 SQLite，首次回填 1 行、重跑 0 行）。
- `test_no_plaintext_equality_queries` 的静态扫描加了 `_code_only()`：先用 `tokenize` 剥掉注释与字符串再扫。
  > 这里拒绝过一个更省事的方案：把 `models/insured.py` 加进白名单。那样会连同**真正的**违例一起豁免掉那个文件——而那正是最该被扫的文件。另外加了自检探针 + `scanned > 50` 断言，防止扫描器哪天悄悄扫了 0 个文件还报绿。
- `tests/openapi_write_smoke.py` **删掉了 `P3_HEAD = "e5f8a1c3d7b2"` 这种 pin 住具体 revision 的断言**：每加一条迁移就要改一次测试，是纯维护负担。改成断言**结构终态**（列在不在），这才是真正要守的不变量。

### 门槛结果（全部为本次新鲜运行）
| 门槛 | 命令 | 结果 |
|---|---|---|
| Python 全量 | 76 个 `tests/*.py` 逐个运行 | **PASS=76 FAIL=0** |
| Java 编译 | `mvn -q compile` | exit 0 |
| Java 测试 | `mvn test` | **Tests run: 14, Failures: 0, Errors: 0** |
| 字节码 | `python3 -m compileall -q backend` | exit 0 |
| 空白 | `git diff --check` | exit 0 |
| Alembic | `alembic heads` | `a3c7e1b9d402 (head)` 单 head |
| 前端 | `cd web && npm run build` | exit 0 |
| 真实 PostgreSQL | 生产 PG 16.15 一次性临时库跑 upgrade/downgrade/重放 | **24 项断言全通过**（见下） |

### 跨语言 parity（两个方向都实测过）
`java-backend/src/test/java/com/xbb/baojing/common/IdNumberCryptoParityTest.java`（6 个用例）。

为什么必须是两个方向：只做 Java 内部 round-trip 永远自洽——哪怕字节序、密钥切分、HMAC 覆盖范围全错也照样"通过"，而真实后果是 Java 写进 `id_number_cipher` 的行 Python 永远解不开，**写入期无感、读取期才炸**的静默数据损坏。

- **Python → Java（自动，每次 `mvn test` 都跑）**：直接解 Python 真实产出的密文常量，通过。这一条同时证明了密钥派生、前16/后16 切分、时间戳偏移、HMAC 覆盖范围、PKCS7 填充全部对齐。
- **Java → Python（落地时手工实测通过）**：
  ```
  gAAAAABrDmjF4Y2jm9FY46VWxlXb5ya3eddbBw6tCui9hJcuRUFWhTDYxjkEX6D3YvbxEorvn2Tx3BFGQgEU171W8Me4JIB0Kmley3g90CN7N1a1FLACI9U=
  → python3 -c "from backend.core.id_number import id_decrypt; print(id_decrypt('…'))"
  → '11010519491231002X'  ✅
  ```
  复验方式：`mvn -Dtest=IdNumberCryptoParityTest test` 会打印一个新 token（`[parity] java-encrypted token for …`），把它喂给上面那行 Python。
- 另外钉住：同号两次密文必须不同（随机 IV——否则密文列本身就成了「谁和谁是同一个人」的等值索引）、hash 必须稳定、篡改/错版本/非 base64 一律抛而不是静默返回错值。
- 测试在设置了 `ID_ENCRYPTION_KEY` 环境变量时自动 skip（向量按开发缺省密钥生成，换密钥解不开不是回归）。

## 真实 PostgreSQL 验证（2026-12-01，已通过）

`scripts/pg_migration_check.py` 走不通（报「缺少 Neon API key」，需 `NEON_API_KEY` 或 `~/.neon_api_key`，而生产早已不在 Neon 上）。改用等价且更强的路径，**经用户授权**：在生产那台 PostgreSQL **16.15** 上建一个一次性库 `p3b_scratch_check`，跑完即删，全程不碰生产库。

为什么比 `pg_migration_check.py` 更强：那个脚本只证明 DDL 能不能跑完。这次是先把库升到 **P3（生产当前版本 `e5f8a1c3d7b2`）**，塞进真实数据再升级，所以连"数据有没有被弄丢"一起验了：

| 阶段 | 验的是什么 | 结果 |
|---|---|---|
| 1 升到 P3 | 复现生产当前结构（明文列在、快照列名为 `id_number`） | 4/4 |
| 2 塞数据 | 甲=双写态、乙=只有明文待回填、丙=空号；申报明细 2 条全号 | 删前校验 SQL 在 PG 上如实报出 1 行孤儿 |
| 3 升到 head | 回填 → 校验 → 脱敏改名 → DROP | 9/9 |
| 4 downgrade | 明文能否从 cipher 完整还原 | 5/5 |
| 5 再升一次 | 可重放 / 幂等，密文没被二次加密或清空 | 3/3 |
| 6 删前校验红测 | 单独验证 | 见下 |
| | | **合计 24 项，0 失败** |

关键几条（不是"应该没问题"，是实测）：
- **乙（只有明文、cipher 为空）被回填，解出的号与原号逐字相同** —— 这是整条迁移唯一会丢数据的地方，现在有实测兜底。
- 丙（空号）三列仍为空，没被塞进 `""` 的密文或 hash。
- 申报明细存量全号已就地脱敏成前 3 后 4，库里**再也 grep 不到任何全号**。
- downgrade 后明文从 cipher 完整还原；申报快照保持脱敏（单向，与迁移文件声明一致）。
- 重放一次 upgrade，密文仍解出原号——没有二次加密。

### 删前校验的红测（这道保险本身也验了）
删前校验是"cipher 没回填成功就别删列"的最后一道闸。它在正常路径上**永远不会触发**（回填刚好在它前面跑完），所以不红测一次，等于这道闸从没被验证过。做法：在临时目录的迁移副本里把回填调用注掉，让孤儿行活到校验那一步——

```
alembic 退出码 = 1
RuntimeError: story-p3b 中止：insured_people 有 1 行明文非空但 cipher 为空，
删除明文列会永久丢失这些证件号。请先确认 ID_ENCRYPTION_KEY 正确并成功执行回填…
明文列是否还在 = True        （整条迁移在同一事务里回滚）
alembic_version = e5f8a1c3d7b2  （没有半升级状态）
乙的明文 = '440524188001010014'  （数据完好）
```

迁移文件随后用备份 md5 比对还原，仓库里的文件未被改动。

### 收尾确认（跑完逐项核对）
临时库已 `DROP DATABASE`、临时目录已删；生产库 `alembic_version` 仍为 `e5f8a1c3d7b2`、明文列仍在、`insured_people` 行数不变；`/opt/xbbzp-baojingyun/app` 时间戳仍是 2026-11-22（未被 rsync 污染）；`xbbzp-baojingyun.service` 仍 `active`。用的是一次性密钥 `p3b-scratch-verify-key-…`，**没有读取也没有改动生产 `ID_ENCRYPTION_KEY`**。

> 复验方式：本次验证脚本是一次性的（已随临时目录删除）。要重跑就按上表的 6 个阶段重建：建临时库 → `alembic upgrade e5f8a1c3d7b2` → 插 3 行人员 + 2 条申报明细 → `alembic upgrade head` → 断言 → `downgrade` → 删库。注意 `backfill_insured_id_numbers` 在非 SQLite 库上遇到开发缺省密钥会抛 `RuntimeError`，所以必须导出一个非缺省的 `ID_ENCRYPTION_KEY`。

## 生产影响

- 生产库 `insured_people` 当前**受影响行数为 0**（明文非空但 cipher 为空的行数 = 0），所以删前校验会直接通过。
- 但 `DROP COLUMN` 是**不可逆的结构变更**（downgrade 能从 cipher 还原值，前提是 `ID_ENCRYPTION_KEY` 没变过）。
- 部署前必须确认生产 `ID_ENCRYPTION_KEY` 是稳定的正式密钥：密钥一变，存量 cipher 全部解不开，而明文列已经没了。
- **已部署生产（2026-12-01 14:58，经用户明确授权）。** 见下节。

## 生产部署记录（2026-12-01）

| 项 | 值 |
|---|---|
| 发布 commit | `cfba1df` |
| 目标 | `139.9.105.198` `/opt/xbbzp-baojingyun/app`，PostgreSQL 16.15，systemd `xbbzp-baojingyun.service` |
| 方式 | rsync `backend/` + `alembic.ini` + `web/dist` → stop → `alembic upgrade head` → start |
| 坑 | rsync **不认 .gitignore**，这次把 `backend/.DS_Store` 带上了生产（已删）。下次 rsync 记得加 `--exclude '.DS_Store'`。 |
| 服务中断 | **1 秒**（14:58:13 → 14:58:14） |
| 版本变化 | `e5f8a1c3d7b2` → `a3c7e1b9d402` |

**部署前备份**（`/root/backups/p3b-predeploy-20261201-145230.*`）：逻辑 dump 420K（已用 `pg_restore -l` 验证可解析，51 个 TABLE DATA 条目）、schema 文本、当前线上代码 tgz 752K。

回滚命令（已记录在部署前，仍可用）：
```
pg_restore -c -d xbbzp_baojingyun_prod /root/backups/p3b-predeploy-20261201-145230.dump
tar xzf /root/backups/p3b-predeploy-20261201-145230.code.tgz -C /opt/xbbzp-baojingyun/app
# 或更轻的一条（已在真实 PG 实测）：alembic downgrade e5f8a1c3d7b2
```

**部署后对活目标的验证**（不是看部署命令说成功）：
- 结构：`alembic_version = a3c7e1b9d402`；`insured_people.id_number` **已不存在**；hash + cipher 两列在；申报快照列已是 `id_number_masked`。
- 启动时的 `Base.metadata.create_all` **没有**把明文列重新建回来（复查两次均为 0）——这是本次唯一值得担心的回退路径。
- 数据完好：`enterprises=13`、`users=29`、`insured_people=0`（与部署前一致）。
- 活目标 HTTP：`http://127.0.0.1:8001/` 200、`/docs` 200；经 nginx 的 `https://bx.xbbzp.com/` 200 且真的返回 SPA（命中 `id="app"`）。
- 核心流程：`POST /api/auth/login` 用错密码返回 **401 + 「账号或密码错误」**，不是 500——证明认证链路（DB 查询 → 密码校验）活着。
- 重启后 3 分钟内日志错误命中 **0**。

> 前置检查（部署前）：生产 `ID_ENCRYPTION_KEY` 已设置、44 位、不是开发缺省值也不是弱占位；受影响行数（明文非空但 cipher 为空）= **0**。全程未读取、未修改生产密钥。

## 顺手修掉的过期描述（不改行为）
- `backend/routers/insured.py:78`、`backend/services/openapi/serializers.py:149` 两处注释还在说「密文空则回退明文」——p3b 之后没有明文列可回退，留着会误导下一个人。
- `Demo/CLAUDE.md` 的「身份证号加密存储（P3 硬化）」整节重写：明确「没有明文列」、描述符语义、拿 `id_number` 写 SQL 条件会抛 `TypeError`、以及申报快照列已改名。

## 给下一个人的提醒
- 要按证件号查人：`InsuredPerson.id_number_hash == id_hash(值)`。直接写 `InsuredPerson.id_number == 值` 会抛 `TypeError`，这是故意的，照错误信息改就行。
- 要全号：Python `person.decrypted_id_number()`、Java `person.plainIdNumber()`。两边都不走属性/getter，就是为了让它在 review 里显眼。
- 申报快照列叫 `id_number_masked`，只存前 3 后 4。别往里塞全号。
- 改 `IdNumberCrypto` 的任何常量或字节序，必须重跑 parity 测试。它失败意味着 Java 会写出 Python 读不回来的行。
