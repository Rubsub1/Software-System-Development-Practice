from dataclasses import replace

from backend.admission import (
    Admission,
    Plan,
    RankedPreference,
    Reason,
    StudentScore,
    calculate_unified_batch,
)
from backend.contracts import RuleParameters


def test_third_batch_gradient_cutoffs_and_tie_numbers():
    # 「小数据人工推演」补充场景 B。不同初中的考生竞争同一统招名额。
    students = {
        1: StudentScore(640, 1, 10),
        2: StudentScore(640, 2, 20),
        3: StudentScore(639, 1, 20),
        4: StudentScore(600, 1, 10),
        5: StudentScore(599, 1, 10),
    }
    choices = [RankedPreference(student_id, 101 if student_id <= 3 else 102, 1)
               for student_id in students]
    result = calculate_unified_batch(
        RuleParameters(600, 680), batch=3, students=students, preferences=reversed(choices),
        plans=[Plan(31, 101, 3, 1, 600), Plan(32, 102, 3, 1, 600)], previously_admitted=(),
    )

    assert result.admissions == (Admission(1, 31, 1), Admission(4, 32, 1))
    assert [(a.student_id, a.grade_group, a.reason) for a in result.attempts] == [
        (1, 2, Reason.ADMITTED), (2, 2, Reason.PLAN_FULL),
        (3, 3, Reason.PLAN_FULL), (4, 3, Reason.ADMITTED),
    ]


def test_third_batch_finishes_high_gradient_before_lower_gradient_first_choice():
    students = {
        1: StudentScore(720, 1, 10),
        2: StudentScore(710, 1, 10),
        3: StudentScore(690, 1, 20),
    }
    choices = [
        RankedPreference(1, 101, 1), RankedPreference(1, 102, 2),
        RankedPreference(2, 102, 1), RankedPreference(2, 103, 2),
        RankedPreference(3, 103, 1),
    ]
    result = calculate_unified_batch(
        RuleParameters(600, 720), batch=3, students=students, preferences=choices,
        plans=[Plan(31, 101, 3, 0), Plan(32, 102, 3, 1), Plan(33, 103, 3, 1)],
        previously_admitted=(),
    )

    assert result.admissions == (Admission(1, 32, 1, 2), Admission(3, 33, 1))
    assert [(a.student_id, a.grade_group, a.pref_no, a.reason) for a in result.attempts] == [
        (1, 1, 1, Reason.PLAN_FULL), (1, 1, 2, Reason.ADMITTED),
        (2, 2, 1, Reason.PLAN_FULL), (3, 2, 1, Reason.ADMITTED),
        (2, 2, 2, Reason.PLAN_FULL),
    ]


def test_fourth_batch_uses_its_own_plans_and_can_admit_at_sixth_choice():
    rules = RuleParameters(492, 492)
    students = {
        1: StudentScore(540, 1, 10), 2: StudentScore(492, 1, 10),
        3: StudentScore(491, 1, 10), 4: StudentScore(560, 1, 10),
    }
    plans = [
        Plan(31, 201, 3, 8),
        Plan(41, 202, 4, 0), Plan(42, 203, 4, 0), Plan(43, 204, 4, 0),
        Plan(44, 205, 4, 0), Plan(45, 206, 4, 0), Plan(46, 207, 4, 1),
        Plan(47, 208, 4, 1),
    ]
    third = calculate_unified_batch(
        rules, batch=3, students=students, preferences=[RankedPreference(1, 201, 1)],
        plans=plans, previously_admitted=(),
    )
    fourth = calculate_unified_batch(
        rules, batch=4, students=students,
        preferences=[
            RankedPreference(1, 208, 1), RankedPreference(3, 207, 1),
            RankedPreference(4, 201, 1),  # 该校只有第三批计划，第四批应视为无计划。
            *(RankedPreference(2, school_id, index)
              for index, school_id in enumerate(range(202, 208), start=1)),
        ],
        plans=[replace(plan, remaining_quota=third.remaining_quotas[plan.plan_id]) for plan in plans],
        previously_admitted=(admission.student_id for admission in third.admissions),
    )

    assert third.admissions == (Admission(1, 31, 1),)
    assert fourth.admissions == (Admission(2, 46, 1, 6),)
    assert [(a.student_id, a.grade_group, a.pref_no, a.reason) for a in fourth.attempts] == [
        (2, 1, 1, Reason.PLAN_FULL), (4, 1, 1, Reason.NO_PLAN),
        (2, 1, 2, Reason.PLAN_FULL), (2, 1, 3, Reason.PLAN_FULL),
        (2, 1, 4, Reason.PLAN_FULL), (2, 1, 5, Reason.PLAN_FULL),
        (2, 1, 6, Reason.ADMITTED),
    ]
    assert third.transfers == fourth.transfers == ()
    assert fourth.remaining_quotas == {31: 7, 41: 0, 42: 0, 43: 0, 44: 0, 45: 0, 46: 0, 47: 1}
