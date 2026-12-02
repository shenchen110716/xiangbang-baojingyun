-- story-p3b（配合 P3）：把 insured_people 的证件号列对齐到 Python 侧的权威形状。
--
-- 为什么 Java 这边要补这一条：java-backend 的 Flyway 基线从 P3 起就没跟过，
-- V1 里 insured_people 仍是明文 id_number、连 hash/cipher 两列都没有。而
-- InsuredPersonMapper 现在 SELECT 的是 id_number_hash / id_number_cipher，
-- 不补这条迁移，Java 镜像连本地都起不来。
--
-- ⚠️ 两条必须读清楚的边界：
--
-- 1. **结构权威仍然是 Python/Alembic**（见 CLAUDE.md）。本文件只是让 Java
--    镜像自己的本地/测试库能跑起来，不是第二份结构定义。真实结构变更一律
--    走 backend/migrations_alembic/，本文件只做跟随。
--
-- 2. **本迁移不会回填密文**——SQL 里没有 Fernet。所以它绝不能是跑在**存有
--    真实数据**的库上的那一条：那样会把明文直接 DROP 掉，而 cipher 还是空的，
--    等于永久丢号。真实数据的唯一安全路径是 Alembic a3c7e1b9d402：它先回填、
--    再逐行校验「明文非空但 cipher 为空」为 0、确认后才 DROP。
--    对应的风险在 application.yml 的 prod profile —— 那里的 Flyway 指着
--    和 Alembic 同一个库（datasource.url 取自 DATABASE_URL 环境变量）
--    且 baseline-on-migrate: true。
--    （注意：这段注释里不能出现「美元号加花括号」那种 Flyway 占位符写法。占位符
--    替换发生在解析之前、不跳过注释，写了就会让本迁移直接解析失败。）
--    Java 应用目前不部署；要部署，必须先把 prod profile 的 flyway 关掉
--    （spring.flyway.enabled: false），否则两套迁移历史会在同一个库上对撞。

ALTER TABLE insured_people ADD COLUMN IF NOT EXISTS id_number_hash VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE insured_people ADD COLUMN IF NOT EXISTS id_number_cipher VARCHAR(255) NOT NULL DEFAULT '';

-- 查重/等值检索唯一入口，对应 Python 侧 InsuredPerson.id_number_hash 的索引。
CREATE INDEX IF NOT EXISTS ix_insured_people_id_number_hash
    ON insured_people (id_number_hash);

-- p3b：明文列下线。IF EXISTS 让本条在已经没有这一列的库上是无操作，
-- 不至于把启动卡死。
ALTER TABLE insured_people DROP COLUMN IF EXISTS id_number;
