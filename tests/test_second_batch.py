import csv
from dataclasses import replace
from pathlib import Path

from backend.admission import (
    Admission,
    FirstPreference,
    Plan,
    RankedPreference,
    Reason,
    SelfRecruitQualification,
    StudentScore,
    Transfer,
    calculate_first_batch,
    calculate_second_batch,
    calculate_unified_batch,
)
from backend.contracts import RuleParameters

SMALL_DATA = Path(__file__).resolve().parents[1] / "data" / "small"
RULES = RuleParameters(492, 700)


def _sample_rows(filename):
    with (SMALL_DATA / filename).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_fixed_sample_matches_manual_four_batch_walkthrough():
    students = {
        int(row["student_id"]): StudentScore(
            int(row["total_score"]), int(row["tie_no"]), int(row["middle_school_id"]),
        )
        for row in _sample_rows("students.csv")
    }
    preferences = _sample_rows("preferences.csv")
    plans = [
        Plan(
            int(row["plan_id"]), int(row["school_id"]), int(row["batch"]),
            int(row["initial_quota"]),
            int(row["plan_control_line"]) if row["plan_control_line"] else None,
            int(row["middle_school_id"]) if row["middle_school_id"] else None,
        )
        for row in _sample_rows("plans.csv")
    ]
    first = calculate_first_batch(
        RULES,
        scores={student_id: student.total_score for student_id, student in students.items()},
        preferences=[
            FirstPreference(int(row["student_id"]), int(row["target_school_id"]))
            for row in preferences if row["batch"] == "1"
        ],
        qualifications=[
            SelfRecruitQualification(
                int(row["student_id"]), int(row["school_id"]),
                int(row["rank_no"]), row["status"] == "有效",
            )
            for row in _sample_rows("qualifications.csv")
        ],
        plans=plans,
    )
    second = calculate_second_batch(
        RULES,
        students=students,
        preferences=[
            RankedPreference(int(row["student_id"]), int(row["target_school_id"]), int(row["pref_no"]))
            for row in preferences if row["batch"] == "2"
        ],
        plans=[
            replace(plan, remaining_quota=first.remaining_quotas[plan.plan_id])
            for plan in plans
        ],
        previously_admitted=[admission.student_id for admission in first.admissions],
    )

    assert len(students) == 16
    assert second.admissions == (
        Admission(15, 3, 1), Admission(12, 3, 2), Admission(10, 10, 1),
        Admission(8, 2, 1), Admission(1, 2, 2), Admission(16, 7, 1, 2),
        Admission(2, 6, 1, 2), Admission(4, 6, 2, 2),
    )
    assert len({admission.student_id for admission in first.admissions + second.admissions}) == 10
    # 以下逐轮结果取自「小数据人工推演」第 4 节。
    admitted, full = Reason.ADMITTED, Reason.PLAN_FULL
    assert [
        (a.grade_group, a.pref_no, a.student_id, a.plan_id, a.reason, a.balance_before, a.balance_after)
        for a in second.attempts
    ] == [
        (1, 1, 15, 3, admitted, 2, 1),
        (2, 1, 12, 3, admitted, 1, 0),
        (3, 1, 10, 10, admitted, 1, 0),
        (4, 1, 8, 2, admitted, 2, 1),
        (4, 1, 1, 2, admitted, 1, 0),
        (4, 1, 16, 3, full, 0, 0),
        (4, 2, 16, 7, admitted, 1, 0),
        (5, 1, 2, 2, full, 0, 0),
        (5, 1, 14, 3, full, 0, 0),
        (5, 1, 9, 7, full, 0, 0),
        (5, 2, 2, 6, admitted, 2, 1),
        (5, 2, 14, 7, full, 0, 0),
        (5, 2, 9, 10, full, 0, 0),
        (5, 3, 14, 10, full, 0, 0),
        (6, 1, 4, 2, full, 0, 0),
        (6, 1, 13, 3, full, 0, 0),
        (6, 2, 4, 6, admitted, 1, 0),
        (6, 2, 13, 7, full, 0, 0),
        (6, 3, 13, 10, full, 0, 0),
    ]
    assert second.transfers == (Transfer(9, 11, 2),)
    assert second.remaining_quotas == {
        1: 0, 2: 0, 3: 0, 4: 2, 5: 0, 6: 0, 7: 0, 8: 2, 9: 0, 10: 0, 11: 5, 12: 3,
    }

    admitted_ids = {admission.student_id for admission in first.admissions + second.admissions}
    third = calculate_unified_batch(
        RULES, batch=3, students=students,
        preferences=[
            RankedPreference(int(row["student_id"]), int(row["target_school_id"]), int(row["pref_no"]))
            for row in preferences if row["batch"] == "3"
        ],
        plans=[replace(plan, remaining_quota=second.remaining_quotas[plan.plan_id]) for plan in plans],
        previously_admitted=admitted_ids,
    )
    # 统招逐轮结果取自「小数据人工推演」第 5、6 节。
    assert third.admissions == (Admission(14, 8, 1), Admission(9, 8, 2), Admission(13, 11, 1))
    assert [
        (a.grade_group, a.pref_no, a.student_id, a.plan_id, a.reason, a.balance_before, a.balance_after)
        for a in third.attempts
    ] == [
        (5, 1, 14, 8, admitted, 2, 1),
        (5, 1, 9, 8, admitted, 1, 0),
        (6, 1, 13, 11, admitted, 5, 4),
    ]
    fourth = calculate_unified_batch(
        RULES, batch=4, students=students,
        preferences=[
            RankedPreference(int(row["student_id"]), int(row["target_school_id"]), int(row["pref_no"]))
            for row in preferences if row["batch"] == "4"
        ],
        plans=[replace(plan, remaining_quota=third.remaining_quotas[plan.plan_id]) for plan in plans],
        previously_admitted=admitted_ids | {admission.student_id for admission in third.admissions},
    )
    assert fourth.admissions == fourth.attempts == ()
    assert first.transfers == third.transfers == fourth.transfers == ()
    assert third.remaining_quotas == fourth.remaining_quotas == {
        1: 0, 2: 0, 3: 0, 4: 2, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10: 0, 11: 4, 12: 3,
    }
    admissions = first.admissions + second.admissions + third.admissions + fourth.admissions
    admitted_ids = {admission.student_id for admission in admissions}
    assert len(admissions) == len(admitted_ids) == 13
    assert students.keys() - admitted_ids == {3, 6, 11}
    assert all(students[student_id].total_score < RULES.minimum_score for student_id in (3, 6, 11))
    assert sum(fourth.remaining_quotas.values()) == 9
    for plan in plans:
        quota = plan.remaining_quota
        for transfer in second.transfers:
            if transfer.from_plan_id == plan.plan_id:
                quota -= transfer.amount
            if transfer.to_plan_id == plan.plan_id:
                quota += transfer.amount
        used = sum(admission.plan_id == plan.plan_id for admission in admissions)
        assert quota == used + fourth.remaining_quotas[plan.plan_id]


def test_grade_bounds_take_priority_then_preference_then_tie_number():
    students = {
        1: StudentScore(700, 1, 1),
        2: StudentScore(699, 1, 1),
        3: StudentScore(660, 1, 1),
        4: StudentScore(699, 2, 1),
        5: StudentScore(659, 2, 1),
        6: StudentScore(659, 1, 1),
    }
    plans = [Plan(plan_id, school_id, 2, 1, middle_school_id=1)
             for plan_id, school_id in ((20, 102), (30, 103), (50, 105))]
    choices = [
        RankedPreference(1, 101, 1), RankedPreference(1, 102, 2),
        RankedPreference(2, 102, 1),
        RankedPreference(3, 103, 1), RankedPreference(3, 105, 2),
        RankedPreference(4, 104, 1), RankedPreference(4, 103, 2),
        RankedPreference(5, 105, 1), RankedPreference(6, 105, 1),
    ]

    result = calculate_second_batch(
        RULES, students=students, preferences=reversed(choices),
        plans=plans, previously_admitted=(),
    )

    assert result.admissions == (Admission(1, 20, 1, 2), Admission(3, 30, 1), Admission(6, 50, 1))
    assert [(a.student_id, a.grade_group, a.pref_no, a.reason) for a in result.attempts] == [
        (1, 1, 1, Reason.NO_ALLOCATED_QUOTA),
        (1, 1, 2, Reason.ADMITTED),
        (2, 2, 1, Reason.PLAN_FULL),
        (3, 2, 1, Reason.ADMITTED),
        (4, 2, 1, Reason.NO_ALLOCATED_QUOTA),
        (4, 2, 2, Reason.PLAN_FULL),
        (6, 3, 1, Reason.ADMITTED),
        (5, 3, 1, Reason.PLAN_FULL),
    ]


def test_control_lines_middle_school_and_two_sources_transfer_into_one_plan():
    rules = RuleParameters(492, 492)
    plans = [
        Plan(21, 201, 2, 2, 512, middle_school_id=10),
        Plan(22, 201, 2, 2, middle_school_id=20),
        Plan(31, 201, 3, 7),
        Plan(32, 202, 3, 3),
        Plan(41, 301, 4, 4),
    ]
    inputs = dict(
        students={
            1: StudentScore(512, 1, 10),
            2: StudentScore(511, 1, 10),
            3: StudentScore(540, 1, 30),
            4: StudentScore(492, 1, 20),
            5: StudentScore(491, 1, 20),
            6: StudentScore(550, 1, 20),
        },
        preferences=[RankedPreference(student_id, 201, 1) for student_id in range(1, 7)],
        plans=plans,
        previously_admitted=(6,),
    )

    result = calculate_second_batch(rules, **inputs)

    assert result.admissions == (Admission(1, 21, 1), Admission(4, 22, 1))
    assert {a.student_id: a.reason for a in result.attempts} == {
        1: Reason.ADMITTED, 2: Reason.BELOW_PLAN_LINE,
        3: Reason.NO_ALLOCATED_QUOTA, 4: Reason.ADMITTED,
    }
    assert {a.grade_group for a in result.attempts} == {1}
    assert result.transfers == (Transfer(21, 31, 1), Transfer(22, 31, 1))
    assert result.remaining_quotas == {21: 0, 22: 0, 31: 9, 32: 3, 41: 4}
    assert calculate_second_batch(rules, **inputs) == result
