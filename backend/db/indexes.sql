-- ============================================================
-- 索引设计（面向 15 万考生规模的投档扫描与查询）
-- 原则：投档按 批次→梯度→志愿轮次 扫描，查询按 考生/计划/学校 维度
-- ============================================================

-- 考生：按初中查生源；按分数段统计与排序
CREATE INDEX IF NOT EXISTS idx_student_ms    ON student(middle_school_id);
CREATE INDEX IF NOT EXISTS idx_student_score ON student(year, total_score);

-- 志愿：按考生取整批志愿（投档轮转）；按目标高中取报考集合（志愿轮次扫描）
CREATE INDEX IF NOT EXISTS idx_pref_student ON preference(year, student_id, batch, pref_no);
CREATE INDEX IF NOT EXISTS idx_pref_target  ON preference(year, batch, target_school_id);

-- 计划：按高中+批次定位计划；第二批按初中定位子计划
CREATE INDEX IF NOT EXISTS idx_plan_school  ON enrollment_plan(year, school_id, batch);
CREATE INDEX IF NOT EXISTS idx_plan_middle  ON enrollment_plan(middle_school_id);

-- 资格：校内考核排名扫描；按考生查资格
CREATE INDEX IF NOT EXISTS idx_qual_rank    ON self_recruit_qual(year, school_id, rank_no);
CREATE INDEX IF NOT EXISTS idx_qual_student ON self_recruit_qual(year, student_id);

-- 运行期：状态扫描（未录取考生集合）、计划余额、录取名单、日志
CREATE INDEX IF NOT EXISTS idx_status_admitted ON run_student_status(run_id, admitted);
CREATE INDEX IF NOT EXISTS idx_state_school    ON run_plan_state(run_id, school_id, batch);
CREATE INDEX IF NOT EXISTS idx_adm_plan        ON admission_result(run_id, plan_id);
CREATE INDEX IF NOT EXISTS idx_log_run         ON admission_log(run_id, batch, action);

-- 结转：按运行与来源批次查流水
CREATE INDEX IF NOT EXISTS idx_flow_run ON carry_over_flow(run_id, from_batch);
