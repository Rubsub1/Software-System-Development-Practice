-- ============================================================
-- 视图层
-- * v_plan_batch1~4  ：设计讨论提示的四张"批次招生计划表"（含计划余额冗余列）
-- * v_second_batch_allocation ：第二批指标分配表（高中+初中）
-- * v_chk_*          ：不变量核对视图（应为空集；供守恒核对与测试使用）
-- 说明：余额按运行隔离，查询时以 run_id 过滤；dao.stats_for_run 提供
--       统计口径（最低录取分/末位考生/完成率）的参数化查询
-- ============================================================

-- 第一批招生计划表（按高中）：[计划, 高中, 初始计划数, 转入, 转出, 已录取, 计划余额]
CREATE VIEW IF NOT EXISTS v_plan_batch1 AS
SELECT st.run_id, p.plan_id, p.year, s.school_id, s.school_name,
       st.initial_quota, st.transferred_in, st.transferred_out,
       st.admitted_count, st.remaining_quota
FROM enrollment_plan p
JOIN school s         ON s.school_id = p.school_id
JOIN run_plan_state st ON st.plan_id = p.plan_id
WHERE p.batch = 1;

-- 第二批招生计划表（高中+初中保存余额）
CREATE VIEW IF NOT EXISTS v_plan_batch2 AS
SELECT st.run_id, p.plan_id, p.year,
       s.school_id  AS high_school_id,   s.school_name  AS high_school_name,
       m.school_id  AS middle_school_id, m.school_name  AS middle_school_name,
       st.initial_quota, st.transferred_in, st.transferred_out,
       st.admitted_count, st.remaining_quota
FROM enrollment_plan p
JOIN school s         ON s.school_id = p.school_id
JOIN school m         ON m.school_id = p.middle_school_id
JOIN run_plan_state st ON st.plan_id = p.plan_id
WHERE p.batch = 2;

-- 第二批指标分配表（同 v_plan_batch2，语义别名，供导入校验与展示）
CREATE VIEW IF NOT EXISTS v_second_batch_allocation AS
SELECT * FROM v_plan_batch2;

-- 第三批招生计划表（按高中）：含转入数
CREATE VIEW IF NOT EXISTS v_plan_batch3 AS
SELECT st.run_id, p.plan_id, p.year, s.school_id, s.school_name,
       st.initial_quota, st.transferred_in, st.transferred_out,
       st.admitted_count, st.remaining_quota
FROM enrollment_plan p
JOIN school s         ON s.school_id = p.school_id
JOIN run_plan_state st ON st.plan_id = p.plan_id
WHERE p.batch = 3;

-- 第四批招生计划表（按高中）：不受第一、二批结转影响
CREATE VIEW IF NOT EXISTS v_plan_batch4 AS
SELECT st.run_id, p.plan_id, p.year, s.school_id, s.school_name,
       st.initial_quota, st.transferred_in, st.transferred_out,
       st.admitted_count, st.remaining_quota
FROM enrollment_plan p
JOIN school s         ON s.school_id = p.school_id
JOIN run_plan_state st ON st.plan_id = p.plan_id
WHERE p.batch = 4;

-- 全计划余额总览（含高中、批次、类别）
CREATE VIEW IF NOT EXISTS v_plan_balance AS
SELECT st.run_id, p.plan_id, p.year, p.batch, p.category,
       s.school_name, m.school_name AS middle_school_name,
       st.initial_quota, st.transferred_in, st.transferred_out,
       st.admitted_count, st.remaining_quota
FROM enrollment_plan p
JOIN school s          ON s.school_id = p.school_id
LEFT JOIN school m     ON m.school_id = p.middle_school_id
JOIN run_plan_state st ON st.plan_id = p.plan_id;

-- ------------------------------------------------------------
-- 不变量核对视图（正确状态下查询结果必须为空）
-- ------------------------------------------------------------

-- ① 计划已录取数 与 录取明细条数 不一致
CREATE VIEW IF NOT EXISTS v_chk_plan_admitted_mismatch AS
SELECT st.run_id, st.plan_id, st.admitted_count,
       (SELECT COUNT(*) FROM admission_result r
         WHERE r.run_id = st.run_id AND r.plan_id = st.plan_id) AS result_cnt
FROM run_plan_state st
WHERE st.admitted_count <>
      (SELECT COUNT(*) FROM admission_result r
        WHERE r.run_id = st.run_id AND r.plan_id = st.plan_id);

-- ② 考生冗余状态(是否已录取) 与 录取明细 不一致
CREATE VIEW IF NOT EXISTS v_chk_status_flag_mismatch AS
SELECT s.run_id, s.student_id, s.admitted
FROM run_student_status s
WHERE (s.admitted = 1) <> EXISTS (
    SELECT 1 FROM admission_result r
     WHERE r.run_id = s.run_id AND r.student_id = s.student_id);

-- ③ 考生冗余状态(录取批次/学校) 与 录取明细 不一致（用 IS NOT 兼顾 NULL）
CREATE VIEW IF NOT EXISTS v_chk_status_detail_mismatch AS
SELECT s.run_id, s.student_id, s.admitted_batch, s.admitted_school_id,
       r.batch AS result_batch, p.school_id AS result_school_id
FROM run_student_status s
JOIN admission_result r ON r.run_id = s.run_id AND r.student_id = s.student_id
JOIN enrollment_plan p  ON p.plan_id = r.plan_id
WHERE s.admitted_batch IS NOT r.batch
   OR s.admitted_school_id IS NOT p.school_id;

-- ④ 结转转入数 与 结转流水不一致（守恒：每条第三批计划的 transferred_in
--    应等于指向它的结转流水合计）
CREATE VIEW IF NOT EXISTS v_chk_transfer_mismatch AS
SELECT st.run_id, st.plan_id, st.transferred_in,
       COALESCE((SELECT SUM(f.amount) FROM carry_over_flow f
                  WHERE f.run_id = st.run_id AND f.to_plan_id = st.plan_id), 0) AS flow_sum
FROM run_plan_state st
WHERE st.transferred_in <>
      COALESCE((SELECT SUM(f.amount) FROM carry_over_flow f
                 WHERE f.run_id = st.run_id AND f.to_plan_id = st.plan_id), 0);

-- ④' 结转转出数 与 结转流水不一致（来源批次：按高中汇总比较，兼容第二批多条子计划）
CREATE VIEW IF NOT EXISTS v_chk_transfer_out_mismatch AS
SELECT st.run_id, st.school_id, st.batch,
       SUM(st.transferred_out) AS out_sum,
       COALESCE((SELECT SUM(f.amount) FROM carry_over_flow f
                  WHERE f.run_id = st.run_id
                    AND f.from_school_id = st.school_id
                    AND f.from_batch = st.batch), 0) AS flow_sum
FROM run_plan_state st
WHERE st.batch IN (1, 2)
GROUP BY st.run_id, st.school_id, st.batch
HAVING out_sum <> flow_sum;

-- ⑤ 名额守恒（按运行汇总）：结转只是校内转移，Σ初始名额 应等于 Σ(已录取+余额)
--    （转入/转出在全校范围内相互抵消，若不相等则由 ⑤' 单独报告）
CREATE VIEW IF NOT EXISTS v_chk_conservation AS
SELECT run_id,
       SUM(initial_quota) AS initial_total,
       SUM(admitted_count + remaining_quota) AS admitted_plus_remaining
FROM run_plan_state
GROUP BY run_id
HAVING initial_total <> admitted_plus_remaining;

-- ⑤' 转入与转出总量平衡（每条结转流水应同时产生一笔转入与一笔转出）
CREATE VIEW IF NOT EXISTS v_chk_transfer_balance AS
SELECT run_id,
       SUM(transferred_in) AS in_total,
       SUM(transferred_out) AS out_total
FROM run_plan_state
GROUP BY run_id
HAVING in_total <> out_total;

-- ⑥ 招生计划初始名额合计 与 学校年度总计划不一致（数据切分漂移检查）
CREATE VIEW IF NOT EXISTS v_chk_plan_total_mismatch AS
SELECT syp.year, syp.school_id, syp.total_quota,
       COALESCE(SUM(p.initial_quota), 0) AS plan_total
FROM school_year_plan syp
LEFT JOIN enrollment_plan p
       ON p.year = syp.year AND p.school_id = syp.school_id
GROUP BY syp.year, syp.school_id
HAVING plan_total <> syp.total_quota;
