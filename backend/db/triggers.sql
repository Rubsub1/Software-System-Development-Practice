-- ============================================================
-- 触发器：数据库层最终防线（应用层校验见 app/validators.py、投档引擎另负责）
-- 全部使用中文 RAISE 消息，满足 NFR-05"错误输入给出可定位提示"
--
-- 注意：SQLite 不保证同一表同一事件多个触发器的执行顺序，因此录取结果的
-- 九重校验合并为一个 BEFORE INSERT 触发器，用固定顺序的 RAISE 短路，
-- 不依赖触发器的创建顺序。
-- ============================================================

-- ------------------------------------------------------------
-- A. 志愿表：志愿上限（第一批1 / 第二批3 / 第三批6 / 第四批6）
-- ------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_pref_limit
BEFORE INSERT ON preference
WHEN (NEW.batch = 1 AND NEW.pref_no > 1)
  OR (NEW.batch = 2 AND NEW.pref_no > 3)
  OR (NEW.batch IN (3, 4) AND NEW.pref_no > 6)
BEGIN
    SELECT RAISE(ABORT, '志愿序号超出该批次上限（第一批1/第二批3/第三批6/第四批6）');
END;

-- ------------------------------------------------------------
-- B. 招生计划表：第四批统招高中不得设置第一、二、三批计划
-- ------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_plan_b4school
BEFORE INSERT ON enrollment_plan
WHEN (SELECT accept_batch FROM school WHERE school_id = NEW.school_id) = 4
 AND NEW.batch <> 4
BEGIN
    SELECT RAISE(ABORT, '第四批统招高中不得设置第一、二、三批计划');
END;

CREATE TRIGGER IF NOT EXISTS trg_plan_b3school
BEFORE INSERT ON enrollment_plan
WHEN (SELECT accept_batch FROM school WHERE school_id = NEW.school_id) = 3
 AND NEW.batch = 4
BEGIN
    SELECT RAISE(ABORT, '第三批统招高中不得设置第四批计划');
END;

-- ------------------------------------------------------------
-- C. 录取结果表：写入前九重校验（合并为单个触发器，执行顺序确定）
--    SQLite 不保证同一事件多个触发器的执行顺序，故不再依赖创建顺序；
--    用一个触发器按下列顺序短路，"SELECT RAISE(...) WHERE 条件" 只在条件成立时中断。
--    顺序：运行状态 → 重复录取 → 超额 → 志愿 → 资格 → 批次
--          → 名额隔离 → 计划控制线 → 全市控制线
-- ------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_admit_cityline;
DROP TRIGGER IF EXISTS trg_admit_line;
DROP TRIGGER IF EXISTS trg_admit_b2_middle;
DROP TRIGGER IF EXISTS trg_admit_batch;
DROP TRIGGER IF EXISTS trg_admit_need_qual;
DROP TRIGGER IF EXISTS trg_admit_need_pref;
DROP TRIGGER IF EXISTS trg_admit_no_over;
DROP TRIGGER IF EXISTS trg_admit_no_dup;
DROP TRIGGER IF EXISTS trg_admit_run_open;
DROP TRIGGER IF EXISTS trg_admit_validate;

CREATE TRIGGER IF NOT EXISTS trg_admit_validate
BEFORE INSERT ON admission_result
BEGIN
    -- ① 运行必须处于"运行中"
    SELECT RAISE(ABORT, '运行已结束或不存在，禁止写入录取记录')
    WHERE (SELECT status FROM simulation_run WHERE run_id = NEW.run_id) IS NOT '运行中';

    -- ② 录取唯一（主键 (run_id, student_id) 为最终防线）
    SELECT RAISE(ABORT, '该考生在本次运行中已录取，禁止重复录取')
    WHERE EXISTS (SELECT 1 FROM run_student_status s
                   WHERE s.run_id = NEW.run_id AND s.student_id = NEW.student_id
                     AND s.admitted = 1);

    -- ③ 防超额（初始+转入-转出-已录取 ≤ 0）
    SELECT RAISE(ABORT, '该计划有效名额已用尽，禁止超额录取')
    WHERE EXISTS (SELECT 1 FROM run_plan_state p
                   WHERE p.run_id = NEW.run_id AND p.plan_id = NEW.plan_id
                     AND p.initial_quota + p.transferred_in - p.transferred_out
                         - p.admitted_count <= 0);

    -- ④ 录取必须对应有效志愿（同年度、同批次、志愿目标=计划所属高中）
    SELECT RAISE(ABORT, '录取记录无对应有效志愿（年度/批次/目标高中不符）')
    WHERE NOT EXISTS (
        SELECT 1 FROM preference f
         WHERE f.year = (SELECT year FROM simulation_run WHERE run_id = NEW.run_id)
           AND f.student_id = NEW.student_id
           AND f.batch = NEW.batch
           AND f.target_school_id =
               (SELECT school_id FROM enrollment_plan WHERE plan_id = NEW.plan_id));

    -- ⑤ 第一批自主招生必须有有效资格
    SELECT RAISE(ABORT, '自主招生录取缺少有效资格记录')
    WHERE NEW.batch = 1 AND NOT EXISTS (
        SELECT 1 FROM self_recruit_qual q
         WHERE q.year = (SELECT year FROM simulation_run WHERE run_id = NEW.run_id)
           AND q.student_id = NEW.student_id
           AND q.status = '有效'
           AND q.school_id =
               (SELECT school_id FROM enrollment_plan WHERE plan_id = NEW.plan_id));

    -- ⑥ 批次一致
    SELECT RAISE(ABORT, '录取批次与计划批次不一致')
    WHERE NEW.batch <> (SELECT batch FROM enrollment_plan WHERE plan_id = NEW.plan_id);

    -- ⑦ 第二批名额隔离：只能使用所属初中获得的名额
    SELECT RAISE(ABORT, '名额分配录取：考生只能使用其所属初中获得的名额')
    WHERE NEW.batch = 2
      AND (SELECT middle_school_id FROM student WHERE student_id = NEW.student_id)
          <> (SELECT middle_school_id FROM enrollment_plan WHERE plan_id = NEW.plan_id);

    -- ⑧ 计划控制线（自主招生/名额分配计划）
    SELECT RAISE(ABORT, '考生总分低于该计划控制线')
    WHERE NEW.batch IN (1, 2)
      AND EXISTS (SELECT 1 FROM enrollment_plan p
                   WHERE p.plan_id = NEW.plan_id
                     AND p.plan_control_line IS NOT NULL
                     AND NEW.total_score < p.plan_control_line);

    -- ⑨ 全市最低控制线 L（运行参数）
    SELECT RAISE(ABORT, '考生总分低于全市公办高中最低控制线')
    WHERE NEW.total_score < (SELECT CAST(json_extract(params_json, '$.L') AS INTEGER)
                              FROM simulation_run WHERE run_id = NEW.run_id);
END;

-- ------------------------------------------------------------
-- D. 录取结果表：写入后实时同步冗余列（核心事务动作）
--    ① 计划已录取数 +1（余额随之由生成列自动扣减）
--    ② 考生状态置"已录取 + 批次 + 学校"
-- ------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_admit_after_sync
AFTER INSERT ON admission_result
BEGIN
    UPDATE run_plan_state
       SET admitted_count = admitted_count + 1
     WHERE run_id = NEW.run_id AND plan_id = NEW.plan_id;

    UPDATE run_student_status
       SET admitted = 1,
           admitted_batch = NEW.batch,
           admitted_school_id = (SELECT school_id FROM enrollment_plan
                                  WHERE plan_id = NEW.plan_id)
     WHERE run_id = NEW.run_id AND student_id = NEW.student_id;
END;

-- ------------------------------------------------------------
-- E. 运行计划状态表：结转转入/转出数只增不减（防重复结转/回退）
--    "每校每批只结转一次"由 carry_over_flow 的 UNIQUE(run_id,from_school_id,from_batch)
--    与应用层幂等检查共同保证
-- ------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_state_transfer_only_up
BEFORE UPDATE OF transferred_in ON run_plan_state
WHEN NEW.transferred_in < OLD.transferred_in
BEGIN
    SELECT RAISE(ABORT, '结转转入数只增不减，禁止回退或重复结转');
END;

CREATE TRIGGER IF NOT EXISTS trg_state_transfer_out_only_up
BEFORE UPDATE OF transferred_out ON run_plan_state
WHEN NEW.transferred_out < OLD.transferred_out
BEGIN
    SELECT RAISE(ABORT, '结转转出数只增不减，禁止回退或重复结转');
END;

-- ------------------------------------------------------------
-- F. 修改（UPDATE）同样受批次/容量规则约束
--    INSERT 已有触发器；这里补齐修改路径，避免"先插合法、再改成非法"绕过
-- ------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_pref_limit_upd
BEFORE UPDATE OF batch, pref_no ON preference
WHEN (NEW.batch = 1 AND NEW.pref_no > 1)
  OR (NEW.batch = 2 AND NEW.pref_no > 3)
  OR (NEW.batch IN (3, 4) AND NEW.pref_no > 6)
BEGIN
    SELECT RAISE(ABORT, '志愿序号超出该批次上限（第一批1/第二批3/第三批6/第四批6）');
END;

CREATE TRIGGER IF NOT EXISTS trg_plan_b4school_upd
BEFORE UPDATE OF school_id, batch ON enrollment_plan
WHEN (SELECT accept_batch FROM school WHERE school_id = NEW.school_id) = 4
 AND NEW.batch <> 4
BEGIN
    SELECT RAISE(ABORT, '第四批统招高中不得设置第一、二、三批计划');
END;

CREATE TRIGGER IF NOT EXISTS trg_plan_b3school_upd
BEFORE UPDATE OF school_id, batch ON enrollment_plan
WHEN (SELECT accept_batch FROM school WHERE school_id = NEW.school_id) = 3
 AND NEW.batch = 4
BEGIN
    SELECT RAISE(ABORT, '第三批统招高中不得设置第四批计划');
END;
