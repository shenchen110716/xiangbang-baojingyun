-- 职业等级词表收口 —— Java/dev 侧对应 Alembic b8f3c6d9e41a。
--
-- ⚠️ 作用范围：**只有 dev profile 的 H2 本地库**。
--    生产 profile 的 Flyway 是 enabled: false（见 application.yml 里 story-p3b 的长注释），
--    Python/Alembic 是生产库结构的唯一权威，生产的三条 CHECK 已由 b8f3c6d9e41a 加好
--    （2026-12-02 已部署并实测存在）。这个文件不会、也绝不该在生产库上跑——
--    谁要重新打开 prod 的 Flyway，先读那段注释，那是一枚会永久丢身份证密文的雷。
--
-- 为什么 dev 侧也必须加：Java 的本地库原先停在已废弃的词表上
-- （V1__baseline.sql:170 的 insured_people.occupation_class DEFAULT '3类'），
-- 而 '3类' 在新词表里根本不存在。不收口的话，本地开发写得进去、线上被 CHECK 拒，
-- 是最难查的那种「我这儿明明是好的」。
--
-- 两步，顺序不可交换：先规范化存量数据，再加约束。
-- 规范化规则与 Alembic 迁移逐条一致：
--   业务表（work_positions / insured_people，允许「待定」）
--     '3类' → 最低档 '1-3类'；NULL / 空 / 词表外的值 → '待定'
--   定价表（plan_tiers，不允许「待定」）
--     '3类' → 最低档；其余词表外的值**不猜**——每一行都是一笔价格，
--     猜错等于悄悄替人定了价。这里靠下面的 ADD CONSTRAINT 自然失败来中止迁移，
--     报错会指出是哪张表的约束不满足（SQL 里没有 RAISE，不打印行 id —— 这是与
--     Alembic 版本唯一的能力差异，已在交接文档记明）。

-- ---- 1. 业务表规范化 ----
UPDATE work_positions SET occupation_class = '1-3类' WHERE occupation_class = '3类';
UPDATE work_positions SET occupation_class = '待定'
 WHERE occupation_class IS NULL
    OR occupation_class NOT IN ('1-3类', '4类', '5类', '超5类', '待定');

UPDATE insured_people SET occupation_class = '1-3类' WHERE occupation_class = '3类';
UPDATE insured_people SET occupation_class = '待定'
 WHERE occupation_class IS NULL
    OR occupation_class NOT IN ('1-3类', '4类', '5类', '超5类', '待定');

-- ---- 2. 定价表规范化（不猜）----
UPDATE plan_tiers SET occupation_class = '1-3类' WHERE occupation_class = '3类';

-- ---- 3. 收掉废弃的默认值 ----
-- 默认值本身就是静默兜底的入口：省略该字段就被悄悄定成某一档。
-- 生产侧三列 default 均为 NULL（2026-12-02 实测），这里对齐。
ALTER TABLE work_positions ALTER COLUMN occupation_class DROP DEFAULT;
ALTER TABLE insured_people ALTER COLUMN occupation_class DROP DEFAULT;

-- ---- 4. 加约束 ----
-- 业务表允许「待定」（待审岗位的状态值），定价表不允许——
-- 拿「待定」去查分档价必须失败，这个「不在」就是不变量。
ALTER TABLE work_positions ADD CONSTRAINT ck_work_positions_occupation_class
  CHECK (occupation_class IN ('1-3类', '4类', '5类', '超5类', '待定'));
ALTER TABLE insured_people ADD CONSTRAINT ck_insured_people_occupation_class
  CHECK (occupation_class IN ('1-3类', '4类', '5类', '超5类', '待定'));
ALTER TABLE plan_tiers ADD CONSTRAINT ck_plan_tiers_occupation_class
  CHECK (occupation_class IN ('1-3类', '4类', '5类', '超5类'));
