# -*- coding: utf-8 -*-
"""可复现虚构数据生成器（FR-03 / 施旭锋）。

特性：
* 全部随机量来自单个 random.Random(seed)，按固定顺序抽取 ——
  同一 profile + seed 输出逐字节一致（manifest 记录每个 CSV 的 SHA256）。
* 不使用任何真实个人信息；姓名由常用字随机组合，属虚构。
* 生成后自检：导入内存库跑全部校验（唯一性、引用关系、切分一致性、志愿规则）。

用法：
    python -m datagen.generate --profile datagen/profiles/small.json  --out data/small
    python -m datagen.generate --profile datagen/profiles/large.json  --out data/large
    python -m datagen.generate --profile ... --out ... --no-check
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import dao, importer  # noqa: E402  (路径处理后导入)

MAX_SCORE = 810
BAND_WIDTH = 40

SURNAME = ["张", "王", "李", "刘", "陈", "杨", "黄", "赵", "周", "吴",
           "徐", "孙", "马", "朱", "胡", "郭", "何", "林", "罗", "郑"]
GIVEN = ["子轩", "雨桐", "浩然", "欣怡", "梓涵", "宇航", "诗涵", "俊杰", "嘉懿", "可馨",
         "志强", "婷婷", "明辉", "晓峰", "文静", "国豪", "丽华", "建成", "春燕", "海涛",
         "思远", "梦琪", "天佑", "语嫣", "鸿飞", "佳琪", "俊熙", "心悦", "博文", "雪梅"]

CSV_FILES = ["schools.csv", "school_year_plans.csv", "plans.csv", "students.csv",
             "qualifications.csv", "preferences.csv"]


def _largest_remainder(total: int, weights: list[int]) -> list[int]:
    """最大余数法：按权重把 total 拆成整数份额（和恰好等于 total）。"""
    wsum = sum(weights)
    if wsum == 0 or total <= 0:
        return [0] * len(weights)
    raw = [total * w / wsum for w in weights]
    base = [int(x) for x in raw]
    rest = total - sum(base)
    order = sorted(range(len(weights)), key=lambda i: (-(raw[i] - base[i]), i))
    for i in order[:rest]:
        base[i] += 1
    return base


def _round_half_up(x: float) -> int:
    return int(x + 0.5)


def generate(profile: dict, out_dir: Path, *, check: bool = True) -> dict:
    seed = int(profile["seed"])
    year = int(profile["year"])
    L = int(profile["L"])
    rng = random.Random(seed)

    num_middle = int(profile["num_middle_schools"])
    num_b3 = int(profile["num_batch3_high"])
    num_b4 = int(profile["num_batch4_high"])
    num_self = int(profile["num_self_recruit_high"])
    num_students = int(profile["num_students"])

    # ---------------------------------------------------------------
    # 1. 学校（初中 1..M；高中 M+1..：第三批在前（含获批自招），第四批在后）
    # ---------------------------------------------------------------
    schools = []          # (school_id, name, type, accept_batch)
    middle_ids = list(range(1, num_middle + 1))
    for i in middle_ids:
        schools.append((i, f"模拟第{i:03d}初中", "middle", None))
    high_ids_b3 = list(range(num_middle + 1, num_middle + 1 + num_b3))
    high_ids_b4 = list(range(num_middle + num_b3 + 1, num_middle + num_b3 + num_b4 + 1))
    self_recruit_ids = set(high_ids_b3[:num_self])          # 获批自招：排名靠前的学校
    for i in high_ids_b3:
        schools.append((i, f"模拟第{i - num_middle:03d}高级中学", "high", 3))
    for i in high_ids_b4:
        schools.append((i, f"模拟第{i - num_middle:03d}高级中学", "high", 4))

    # ---------------------------------------------------------------
    # 2. 初中规模 → 考生分布；高中总计划
    # ---------------------------------------------------------------
    if profile.get("middle_sizes"):
        middle_sizes = [int(x) for x in profile["middle_sizes"]]
        assert len(middle_sizes) == num_middle and sum(middle_sizes) == num_students
    else:
        base = num_students // num_middle
        middle_sizes = [base] * num_middle
        for i in range(num_students - base * num_middle):
            middle_sizes[i] += 1

    if profile.get("school_totals"):                    # 小数据：手工指定
        school_totals = {sid: int(t) for sid, t in
                         zip(high_ids_b3 + high_ids_b4, profile["school_totals"])}
    else:
        ht = profile["high_total"]
        school_totals = {}
        for sid in high_ids_b3:
            t = int(round(rng.gauss(ht["batch3_mu"], ht["batch3_sigma"])))
            school_totals[sid] = max(ht["batch3_min"], min(ht["batch3_max"], t))
        for sid in high_ids_b4:
            t = int(round(rng.gauss(ht["batch4_mu"], ht["batch4_sigma"])))
            school_totals[sid] = max(ht["batch4_min"], min(ht["batch4_max"], t))

    # ---------------------------------------------------------------
    # 3. 招生计划（切分约定：自招10% → 名额分配50% → 第三批统招；第四批=全额）
    #    名额分配按各初中毕业生占比最大余数法拆分到初中（每初中一行子计划）
    # ---------------------------------------------------------------
    plans = []          # (plan_id, year, school_id, batch, category, initial, line, middle)
    b2_alloc: dict[int, dict[int, int]] = {}            # school_id → {middle_id: quota}
    pid = 0
    for sid in high_ids_b3:
        total = school_totals[sid]
        if sid in self_recruit_ids:
            b1 = _round_half_up(total * 0.10)
        else:
            b1 = 0
        b2 = _round_half_up(total * 0.50)
        b3 = total - b1 - b2
        if b1 > 0:
            cl = profile["control_line"]
            line = L + int(cl["b1_base"]) + rng.randint(0, int(cl["b1_jitter"]))
            plans.append((pid := pid + 1, year, sid, 1, "自主招生", b1, min(line, MAX_SCORE), None))
        alloc = _largest_remainder(b2, middle_sizes)
        cl = profile["control_line"]
        line2 = L + int(cl["b2_base"]) + rng.randint(0, int(cl["b2_jitter"]))
        alloc_map = {}
        for mid, q in zip(middle_ids, alloc):
            if q > 0:
                plans.append((pid := pid + 1, year, sid, 2, "名额分配", q, min(line2, MAX_SCORE), mid))
                alloc_map[mid] = q
        b2_alloc[sid] = alloc_map
        if b3 > 0:
            plans.append((pid := pid + 1, year, sid, 3, "统招", b3, None, None))
    for sid in high_ids_b4:
        plans.append((pid := pid + 1, year, sid, 4, "统招", school_totals[sid], None, None))

    # ---------------------------------------------------------------
    # 4. 考生（虚构姓名、总分正态截断、同总分内随机分配唯一同分序号）
    # ---------------------------------------------------------------
    sc = profile["score"]
    students = []       # (student_id, year, name, middle_id, score, tie_no)
    sid = 0
    for mid, size in zip(middle_ids, middle_sizes):
        for _ in range(size):
            sid += 1
            score = int(round(rng.gauss(sc["mu"], sc["sigma"])))
            score = max(int(sc["min"]), min(int(sc["max"]), score))
            name = rng.choice(SURNAME) + rng.choice(GIVEN)
            students.append([sid, year, name, mid, score, 0])

    # 同分序号：按总分分组，组内随机排列赋 1..k（同一总分内唯一、越小越优先）
    by_score: dict[int, list[int]] = {}
    for idx, st in enumerate(students):
        by_score.setdefault(st[4], []).append(idx)
    for score in sorted(by_score):
        idxs = by_score[score]
        rng.shuffle(idxs)
        for k, idx in enumerate(idxs, start=1):
            students[idx][5] = k

    # ---------------------------------------------------------------
    # 5. 自主招生资格（每所获批自招高中：从达线考生中按分排序抽考核名单，
    #    排名按分数降序+随机平局，校内唯一；每考生至多一所学校资格）
    # ---------------------------------------------------------------
    quals = []          # (year, school_id, student_id, status, rank_no)
    qualified_owner: dict[int, int] = {}
    ordered_students = sorted(students, key=lambda s: (-s[4], s[5]))
    factor = int(profile.get("qual_pool_factor", 3))
    cl = profile["control_line"]
    for sch_id in [h for h in high_ids_b3 if h in self_recruit_ids]:
        line1 = next(p[6] for p in plans if p[2] == sch_id and p[3] == 1)
        quota = next(p[5] for p in plans if p[2] == sch_id and p[3] == 1)
        pool_size = quota * factor
        eligible = [s for s in ordered_students
                    if s[4] >= line1 and s[0] not in qualified_owner]
        if not eligible:
            continue
        picked = rng.sample(eligible, min(pool_size, len(eligible)))
        picked.sort(key=lambda s: (-s[4], rng.random()))
        for rank, s in enumerate(picked, start=1):
            qualified_owner[s[0]] = sch_id
            quals.append((year, sch_id, s[0], "有效", rank))

    # ---------------------------------------------------------------
    # 6. 志愿（分数段匹配 + 逐步轮次；序号从 1 连续）
    #    批次1：有资格考生按概率填报资格校；批次2：本校有名额的高中为主；
    #    批次3/4：按分数段排序的学校序列中连续截取（含一定噪声）
    # ---------------------------------------------------------------
    tier_b3 = {h: MAX_SCORE - 30 - i * (280 / max(1, num_b3 - 1)) for i, h in enumerate(high_ids_b3)}
    tier_b4 = {h: L + 45 - i * (40 / max(1, num_b4 - 1)) for i, h in enumerate(high_ids_b4)}

    def band_order(school_ids: list[int], tiers: dict[int, float], center: float) -> list[int]:
        return sorted(school_ids, key=lambda s: abs(tiers[s] - center) + rng.uniform(0, 50))

    n_bands = (MAX_SCORE - 300) // BAND_WIDTH + 1
    order_b3 = {b: band_order(high_ids_b3, tier_b3, 300 + b * BAND_WIDTH + 20)
                for b in range(n_bands)}
    order_b4 = {b: band_order(high_ids_b4, tier_b4, 300 + b * BAND_WIDTH + 20)
                for b in range(n_bands)}
    cand_b2 = {mid: sorted([s for s in high_ids_b3 if mid in b2_alloc[s]],
                           key=lambda s: -tier_b3[s])
               for mid in middle_ids}

    kw = profile["pref_k_weights"]
    b2_rand_p = float(profile.get("b2_random_prob", 0.05))
    fill_b1 = float(profile.get("pref_fill_b1_prob", 0.85))

    prefs = []          # (pref_id, year, student_id, batch, pref_no, target_school_id)
    fid = 0
    for st in students:
        score, mid = st[4], st[3]
        band = max(0, (score - 300) // BAND_WIDTH)

        # 第一批（志愿上限 1）
        if st[0] in qualified_owner and rng.random() < fill_b1:
            fid += 1
            prefs.append((fid, year, st[0], 1, 1, qualified_owner[st[0]]))

        # 第二批（上限 3；95% 填报本校有名额的高中，5% 随机 → 触发"该校无你校名额"路径）
        k2 = rng.choices(range(len(kw["b2"])), weights=kw["b2"])[0]
        cands = list(cand_b2[mid])
        if cands and k2 > 0:
            k2 = min(k2, len(cands))
            start = rng.randrange(0, len(cands) - k2 + 1)
            picks = cands[start:start + k2]
            if rng.random() < b2_rand_p:
                repl = rng.randrange(len(picks))
                picks[repl] = rng.choice(high_ids_b3)
                picks = list(dict.fromkeys(picks))          # 去重保持顺序
            for no, target in enumerate(picks, start=1):
                fid += 1
                prefs.append((fid, year, st[0], 2, no, target))

        # 第三批（上限 6；分数段匹配序列中连续截取）
        k3 = rng.choices(range(len(kw["b3"])), weights=kw["b3"])[0]
        seq = order_b3[min(band, n_bands - 1)]
        if seq and k3 > 0:
            k3 = min(k3, len(seq))
            start = rng.randrange(0, len(seq) - k3 + 1)
            for no, target in enumerate(seq[start:start + k3], start=1):
                fid += 1
                prefs.append((fid, year, st[0], 3, no, target))

        # 第四批（上限 6；低分考生填报更多，高分考生少量保底）
        if score >= 640:
            wb = kw["b4_high"]
        else:
            wb = kw["b4_low"]
        k4 = rng.choices(range(len(wb)), weights=wb)[0]
        seq4 = order_b4[min(band, n_bands - 1)]
        if seq4 and k4 > 0:
            k4 = min(k4, len(seq4))
            start = rng.randrange(0, len(seq4) - k4 + 1)
            for no, target in enumerate(seq4[start:start + k4], start=1):
                fid += 1
                prefs.append((fid, year, st[0], 4, no, target))

    # ---------------------------------------------------------------
    # 7. 写 CSV（固定行序 + \n 行尾 → 可复现）
    # ---------------------------------------------------------------
    out_dir.mkdir(parents=True, exist_ok=True)

    def write_csv(name: str, header: list[str], rows: list[tuple]) -> None:
        # utf-8-sig：写入 BOM，Excel 双击打开时按 UTF-8 解析，避免中文姓名变乱码
        with open(out_dir / name, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(header)
            w.writerows(rows)

    write_csv("schools.csv", ["school_id", "school_name", "school_type", "accept_batch"], schools)
    write_csv("school_year_plans.csv",
              ["year", "school_id", "total_quota", "has_self_recruit"],
              [(year, s, school_totals[s], 1 if s in self_recruit_ids else 0)
               for s in high_ids_b3 + high_ids_b4])
    write_csv("plans.csv",
              ["plan_id", "year", "school_id", "batch", "category",
               "initial_quota", "plan_control_line", "middle_school_id"], plans)
    write_csv("students.csv",
              ["student_id", "year", "student_name", "middle_school_id",
               "total_score", "tie_no"], [tuple(s) for s in students])
    write_csv("qualifications.csv",
              ["year", "school_id", "student_id", "status", "rank_no"], quals)
    write_csv("preferences.csv",
              ["pref_id", "year", "student_id", "batch", "pref_no", "target_school_id"], prefs)

    sha = {name: hashlib.sha256((out_dir / name).read_bytes()).hexdigest() for name in CSV_FILES}
    run_params = {
        "L": L,
        "G1": int(profile.get("G1", 700)),
        "delta": int(profile.get("delta", 40)),
    }
    manifest = {
        "format_version": 1,
        "profile_name": profile.get("profile_name", ""),
        "seed": seed,
        "year": year,
        "params": run_params,
        "row_counts": {
            "schools": len(schools), "school_year_plans": len(high_ids_b3 + high_ids_b4),
            "plans": len(plans), "students": len(students),
            "qualifications": len(quals), "preferences": len(prefs),
            "total_quota_supply": sum(school_totals.values()),
        },
        "sha256": sha,
        "note": "全部数据为虚构，姓名由常用字随机组合生成，不对应任何真实个人。",
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    # ---------------------------------------------------------------
    # 8. 自检：导入内存库跑全部校验 + 空运行守恒冒烟
    # ---------------------------------------------------------------
    if check:
        conn = dao.connect(":memory:")
        dao.init_db(conn)
        result = importer.import_dir(conn, out_dir)
        run_id = dao.begin_run(conn, year, run_params)
        rep = dao.conservation_report(conn, run_id)
        assert rep["ok"], f"守恒自检失败：{rep}"
        conn.close()
        manifest["self_check"] = "passed"
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

    return manifest


def load_profile(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成可复现的虚构招生数据（小数据/15万考生）")
    ap.add_argument("--profile", required=True, help="profile JSON 路径")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--no-check", action="store_true", help="跳过导入自检（大数据量提速）")
    args = ap.parse_args(argv)

    profile = load_profile(args.profile)
    manifest = generate(profile, Path(args.out), check=not args.no_check)
    print(f"[generate] 输出目录：{args.out}")
    print(f"[generate] 行数统计：{json.dumps(manifest['row_counts'], ensure_ascii=False)}")
    print(f"[generate] seed={manifest['seed']}，同 profile+seed 可复现（SHA256 已记录于 manifest.json）")
    if "self_check" in manifest:
        print("[generate] 自检：导入内存库通过全部校验，空运行守恒核对通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
