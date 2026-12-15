-- ============================================================
-- 简化广州中考公办高中录取模拟系统 —— 数据库表结构
-- 负责人：施旭锋（数据库建模、数据管理、数据生成与一致性）
-- 依赖：SQLite 3.35+（生成列）、JSON1 扩展（Python 3.13 自带满足）
-- 约定：
--   * 批次 1=自主招生 2=名额分配 3=第三批统招 4=第四批统招
--   * 只有第三批统招高中可设第一、二批计划；第四批高中只有第四批计划
--   * 运行期冗余余额/状态按"运行"隔离存储（run_plan_state / run_student_status），
--     由触发器实时同步，满足"实时更新冗余列"与"多次运行结果相互隔离"
-- ============================================================

-- ------------------------------------------------------------
-- 1. 学校表（高中与初中统一存储）
--    最低信息要求：学校编号、名称；高中类型及统招接收批次
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS school (
    school_id    INTEGER PRIMARY KEY,
    school_name  TEXT    NOT NULL UNIQUE,
    school_type  TEXT    NOT NULL CHECK (school_type IN ('high', 'middle')),
    accept_batch INTEGER CHECK (accept_batch IN (3, 4) OR accept_batch IS NULL),
    CHECK (school_type <> 'high'   OR accept_batch IN (3, 4)),   -- 高中必须声明统招接收批次
    CHECK (school_type <> 'middle' OR accept_batch IS NULL)      -- 初中不设接收批次
);

-- ------------------------------------------------------------
-- 2. 学校年度招生总计划（切分规则的输入源）
--    总计划 → 第一批(获批自招时10%) → 名额分配50% → 第三批统招(剩余)
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS school_year_plan (
    id               INTEGER PRIMARY KEY,
    year             INTEGER NOT NULL,
    school_id        INTEGER NOT NULL REFERENCES school(school_id),
    total_quota      INTEGER NOT NULL CHECK (total_quota > 0),
    has_self_recruit INTEGER NOT NULL DEFAULT 0 CHECK (has_self_recruit IN (0, 1)),
    UNIQUE (year, school_id)
);

-- ------------------------------------------------------------
-- 3. 招生计划表（一条计划一行；第二批按"高中+初中"拆分为多行）
--    initial_quota 为初始名额；transferred_in 为结转转入（由流水驱动）
--    设计讨论提示的四张"批次招生计划表"由视图 v_plan_batch1~4 提供
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrollment_plan (
    plan_id           INTEGER PRIMARY KEY,
    year              INTEGER NOT NULL,
    school_id         INTEGER NOT NULL REFERENCES school(school_id),
    batch             INTEGER NOT NULL CHECK (batch IN (1, 2, 3, 4)),
    category          TEXT    NOT NULL CHECK (category IN ('自主招生', '名额分配', '统招')),
    initial_quota     INTEGER NOT NULL CHECK (initial_quota >= 0),
    plan_control_line INTEGER CHECK (plan_control_line IS NULL OR plan_control_line >= 0),
    middle_school_id  INTEGER REFERENCES school(school_id),      -- 名额分配子计划关联初中
    UNIQUE (year, school_id, batch, category, middle_school_id),
    CHECK (batch <> 1 OR category = '自主招生'),
    CHECK (batch <> 2 OR category = '名额分配'),
    CHECK (batch NOT IN (3, 4) OR category = '统招'),
    CHECK (batch <> 2 OR middle_school_id IS NOT NULL),           -- 第二批必须关联初中
    CHECK (batch  = 2 OR middle_school_id IS NULL)
);

-- ------------------------------------------------------------
-- 4. 考生表（总分 + 同分序号，同一总分内同分序号唯一）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS student (
    student_id       INTEGER PRIMARY KEY,
    year             INTEGER NOT NULL,
    student_name     TEXT    NOT NULL,
    middle_school_id INTEGER NOT NULL REFERENCES school(school_id),
    total_score      INTEGER NOT NULL CHECK (total_score BETWEEN 0 AND 810),
    tie_no           INTEGER NOT NULL CHECK (tie_no >= 1),
    UNIQUE (year, total_score, tie_no)                            -- 分数表格：总分+同分排位
);

-- ------------------------------------------------------------
-- 5. 自主招生资格表（资格状态、考核排名校内唯一）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS self_recruit_qual (
    id         INTEGER PRIMARY KEY,
    year       INTEGER NOT NULL,
    school_id  INTEGER NOT NULL REFERENCES school(school_id),
    student_id INTEGER NOT NULL REFERENCES student(student_id),
    status     TEXT    NOT NULL DEFAULT '有效' CHECK (status IN ('有效', '无效')),
    rank_no    INTEGER NOT NULL CHECK (rank_no >= 1),
    UNIQUE (year, school_id, student_id),
    UNIQUE (year, school_id, rank_no)
);

-- ------------------------------------------------------------
-- 6. 志愿表（年度、考生、批次、志愿序号、目标高中）
--    志愿上限：第一批1 / 第二批3 / 第三批6 / 第四批6（触发器强制）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS preference (
    pref_id          INTEGER PRIMARY KEY,
    year             INTEGER NOT NULL,
    student_id       INTEGER NOT NULL REFERENCES student(student_id),
    batch            INTEGER NOT NULL CHECK (batch IN (1, 2, 3, 4)),
    pref_no          INTEGER NOT NULL CHECK (pref_no >= 1),
    target_school_id INTEGER NOT NULL REFERENCES school(school_id),
    UNIQUE (year, student_id, batch, pref_no),
    UNIQUE (year, student_id, batch, target_school_id)            -- 同批不可重复报同一校
);

-- ------------------------------------------------------------
-- 7. 模拟运行表（运行编号、规则参数、数据版本；一次运行一个隔离环境）
--    params_json 形如 {"L":492,"G1":689,"delta":40}
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS simulation_run (
    run_id       INTEGER PRIMARY KEY,
    year         INTEGER NOT NULL,
    data_version TEXT    NOT NULL,
    params_json  TEXT    NOT NULL,
    mode         TEXT    CHECK (mode IN ('single_batch', 'full')),
    status       TEXT    NOT NULL DEFAULT '运行中'
                 CHECK (status IN ('运行中', '已完成', '失败')),
    started_at   TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    finished_at  TEXT
);

-- ------------------------------------------------------------
-- 8. 运行考生状态表（冗余列：是否已录取、录取批次、录取学校）
--    即设计讨论提示中的"学生录取表冗余列"，按运行隔离、实时更新
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS run_student_status (
    run_id             INTEGER NOT NULL REFERENCES simulation_run(run_id),
    student_id         INTEGER NOT NULL REFERENCES student(student_id),
    admitted           INTEGER NOT NULL DEFAULT 0 CHECK (admitted IN (0, 1)),
    admitted_batch     INTEGER CHECK (admitted_batch IN (1, 2, 3, 4)),
    admitted_school_id INTEGER REFERENCES school(school_id),
    PRIMARY KEY (run_id, student_id),
    -- 冗余列内部一致：未录取时批次/学校必须为空；已录取时必须回填
    CHECK (
        (admitted = 0 AND admitted_batch IS NULL AND admitted_school_id IS NULL)
        OR (admitted = 1 AND admitted_batch IS NOT NULL AND admitted_school_id IS NOT NULL)
    )
);

-- ------------------------------------------------------------
-- 9. 运行计划状态表（冗余列：各批次计划余额，按高中/高中+初中）
--    initial_quota 为运行开始时的快照（保证运行期间输入不可变）；
--    transferred_in / transferred_out 为结转转入/转出（由结转流水驱动）；
--    remaining_quota 为生成列，恒等于 初始+转入-转出-已录取，永不失衡
--    任务书约束④：初始名额加转入、减转出 = 已录取人数 + 剩余人数
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS run_plan_state (
    run_id             INTEGER NOT NULL REFERENCES simulation_run(run_id),
    plan_id            INTEGER NOT NULL REFERENCES enrollment_plan(plan_id),
    batch              INTEGER NOT NULL,
    school_id          INTEGER NOT NULL,
    middle_school_id   INTEGER,
    initial_quota      INTEGER NOT NULL CHECK (initial_quota >= 0),
    transferred_in     INTEGER NOT NULL DEFAULT 0 CHECK (transferred_in >= 0),
    transferred_out    INTEGER NOT NULL DEFAULT 0 CHECK (transferred_out >= 0),
    admitted_count     INTEGER NOT NULL DEFAULT 0 CHECK (admitted_count >= 0),
    remaining_quota    INTEGER GENERATED ALWAYS AS
                       (initial_quota + transferred_in - transferred_out - admitted_count) VIRTUAL,
    PRIMARY KEY (run_id, plan_id),
    CHECK (initial_quota + transferred_in - transferred_out - admitted_count >= 0)  -- 硬性防超额
);

-- ------------------------------------------------------------
-- 10. 录取结果表（每运行每考生至多一条 → 录取唯一；投档顺序按计划内记录）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS admission_result (
    run_id      INTEGER NOT NULL REFERENCES simulation_run(run_id),
    student_id  INTEGER NOT NULL REFERENCES student(student_id),
    plan_id     INTEGER NOT NULL REFERENCES enrollment_plan(plan_id),
    batch       INTEGER NOT NULL CHECK (batch IN (1, 2, 3, 4)),
    pref_no     INTEGER CHECK (pref_no >= 1),
    total_score INTEGER NOT NULL,
    tie_no      INTEGER NOT NULL,
    admit_order INTEGER NOT NULL,                                  -- 计划内投档顺序（1 起）
    PRIMARY KEY (run_id, student_id),                              -- ① 每名考生每次运行至多录取一次
    UNIQUE (run_id, plan_id, admit_order)
);

-- ------------------------------------------------------------
-- 11. 投档日志表（录取或跳过理由、当时余额；可解释性 NFR-03）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS admission_log (
    log_id            INTEGER PRIMARY KEY,
    run_id            INTEGER NOT NULL REFERENCES simulation_run(run_id),
    batch             INTEGER,
    grade_group       INTEGER,                                     -- 梯度档位（1 为最高档）
    pref_no           INTEGER,
    plan_id           INTEGER,
    student_id        INTEGER,
    action            TEXT NOT NULL,                               -- 录取/跳过/结转/批次开始/运行开始等
    reason            TEXT,
    balance_snapshot  TEXT,                                        -- 当时余额(JSON)
    created_at        TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ------------------------------------------------------------
-- 12. 结转流水表（剩余名额来源与去向；每校每批只结转一次）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS carry_over_flow (
    flow_id        INTEGER PRIMARY KEY,
    run_id         INTEGER NOT NULL REFERENCES simulation_run(run_id),
    from_batch     INTEGER NOT NULL CHECK (from_batch IN (1, 2)),
    from_school_id INTEGER NOT NULL REFERENCES school(school_id),
    to_plan_id     INTEGER NOT NULL REFERENCES enrollment_plan(plan_id),
    amount         INTEGER NOT NULL CHECK (amount >= 0),
    detail_json    TEXT,                                           -- 第二批按初中明细余额
    created_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (run_id, from_school_id, from_batch)                    -- 只结转一次（幂等防线）
);

-- ------------------------------------------------------------
-- 13. 数据版本登记表（NFR-01 可复现：运行关联不可变输入版本）
--     version 由 importer 按内容指纹登记；simulation_run.data_version 引用
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS data_version_registry (
    version     TEXT PRIMARY KEY,
    fingerprint TEXT    NOT NULL,
    year        INTEGER,
    note        TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);
