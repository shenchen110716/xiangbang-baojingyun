# openapi-p3b-drop-plaintext（story-p3b：删除明文证件号列）

- **状态**：implementation complete，Python + Java 全部测试门槛绿；**一道门槛未过**：新迁移未在真实 PostgreSQL 上跑过（缺 Neon 凭据，详见「未完成的门槛」）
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
| 真实 PostgreSQL | `python3 scripts/pg_migration_check.py` | ❌ **未执行**（见下） |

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

## 未完成的门槛（阻塞合并）

**新迁移未在真实 PostgreSQL 上执行过。** `python3 scripts/pg_migration_check.py` 报「缺少 Neon API key」（需 `NEON_API_KEY` 或 `~/.neon_api_key`）。

CLAUDE.md 对这一条写得很直接，且有前车之鉴：v4.2 Phase 2 的 `server_default=sa.text("1")` 通过了全部 SQLite 测试，却在生产部署时被 PostgreSQL 拒绝。本迁移的风险点与那次不同类（没有布尔列默认值），主要是 `ALTER TABLE ... RENAME COLUMN` 与 `DROP COLUMN` 的 PostgreSQL 行为——这两个都是 PG 原生支持的操作，但**"应该没问题"不是证据**。

两条可选路径（待用户定）：
1. 提供 Neon 凭据，跑 `scripts/pg_migration_check.py`。
2. 在生产那台 PostgreSQL 16（`139.9.105.198`）上建一个**一次性空库**跑一遍 `alembic upgrade head` 再删掉——真实 PG、不碰生产数据。需要用户授权在生产机上建删临时库。

## 生产影响

- 生产库 `insured_people` 当前**受影响行数为 0**（明文非空但 cipher 为空的行数 = 0），所以删前校验会直接通过。
- 但 `DROP COLUMN` 是**不可逆的结构变更**（downgrade 能从 cipher 还原值，前提是 `ID_ENCRYPTION_KEY` 没变过）。
- 部署前必须确认生产 `ID_ENCRYPTION_KEY` 是稳定的正式密钥：密钥一变，存量 cipher 全部解不开，而明文列已经没了。
- **尚未部署，等用户对本次发布的明确授权。**

## 顺手修掉的过期描述（不改行为）
- `backend/routers/insured.py:78`、`backend/services/openapi/serializers.py:149` 两处注释还在说「密文空则回退明文」——p3b 之后没有明文列可回退，留着会误导下一个人。
- `Demo/CLAUDE.md` 的「身份证号加密存储（P3 硬化）」整节重写：明确「没有明文列」、描述符语义、拿 `id_number` 写 SQL 条件会抛 `TypeError`、以及申报快照列已改名。

## 给下一个人的提醒
- 要按证件号查人：`InsuredPerson.id_number_hash == id_hash(值)`。直接写 `InsuredPerson.id_number == 值` 会抛 `TypeError`，这是故意的，照错误信息改就行。
- 要全号：Python `person.decrypted_id_number()`、Java `person.plainIdNumber()`。两边都不走属性/getter，就是为了让它在 review 里显眼。
- 申报快照列叫 `id_number_masked`，只存前 3 后 4。别往里塞全号。
- 改 `IdNumberCrypto` 的任何常量或字节序，必须重跑 parity 测试。它失败意味着 Java 会写出 Python 读不回来的行。
