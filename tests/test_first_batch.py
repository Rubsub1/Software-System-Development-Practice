import csv
from pathlib import Path

from backend.admission import (
    Admission,
    Attempt,
    FirstPreference,
    Plan,
    Reason,
    SelfRecruitQualification,
    Transfer,
    calculate_first_batch,
)
from backend.contracts import RuleParameters

SMALL_DATA = Path(__file__).resolve().parents[1] / "data" / "small"
RULES = RuleParameters(492, 700)


def _sample_rows(filename):
    with (SMALL_DATA / filename).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_fixed_small_data_matches_manual_first_batch():
    scores = {
        int(row["student_id"]): int(row["total_score"])
        for row in _sample_rows("students.csv")
    }
    preferences = [
        FirstPreference(int(row["student_id"]), int(row["target_school_id"]))
        for row in _sample_rows("preferences.csv")
        if row["batch"] == "1"
    ]
    qualifications = [
        SelfRecruitQualification(
            int(row["student_id"]), int(row["school_id"]), int(row["rank_no"]),
            row["status"] == "有效",
        )
        for row in _sample_rows("qualifications.csv")
    ]
    plans = [
        Plan(
            int(row["plan_id"]), int(row["school_id"]), int(row["batch"]),
            int(row["initial_quota"]),
            int(row["plan_control_line"]) if row["plan_control_line"] else None,
        )
        for row in _sample_rows("plans.csv")
    ]

    result = calculate_first_batch(
        RULES, scores=scores, preferences=preferences, qualifications=qualifications, plans=plans,
    )

    assert len(scores) == 16
    assert result.admissions == (Admission(5, 1, 1), Admission(7, 5, 1))
    assert result.attempts == (
        Attempt(5, 3, 1, Reason.ADMITTED, 1, 0),
        Attempt(7, 4, 5, Reason.ADMITTED, 1, 0),
        Attempt(9, 4, 5, Reason.PLAN_FULL, 0, 0),
    )
    assert result.remaining_quotas == {
        1: 0, 2: 2, 3: 2, 4: 2, 5: 0, 6: 2, 7: 1, 8: 2, 9: 2, 10: 1, 11: 3, 12: 3,
    }
    assert result.transfers == ()


def test_exact_plan_line_rank_priority_and_school_qualification():
    result = calculate_first_batch(
        RULES,
        scores={1: 515, 2: 700, 3: 514, 4: 765, 5: 730, 6: 755},
        preferences=[FirstPreference(student_id, 101) for student_id in (4, 6, 3, 2, 1)],
        qualifications=[
            SelfRecruitQualification(1, 101, 1, True),
            SelfRecruitQualification(2, 101, 2, True),
            SelfRecruitQualification(3, 101, 3, True),
            SelfRecruitQualification(4, 102, 1, True),  # 有另一校资格
            SelfRecruitQualification(5, 101, 4, True),  # 未填志愿
            SelfRecruitQualification(6, 101, 5, False),  # 资格无效
        ],
        plans=[Plan(11, 101, 1, 1, 515)],
    )

    assert result.admissions == (Admission(1, 11, 1),)
    assert {attempt.student_id: attempt.reason for attempt in result.attempts} == {
        1: Reason.ADMITTED,
        2: Reason.PLAN_FULL,
        3: Reason.BELOW_PLAN_LINE,
        4: Reason.NO_QUALIFICATION,
        6: Reason.NO_QUALIFICATION,
    }


def test_unused_seats_transfer_to_same_school_and_other_batches_are_unchanged():
    plans = [
        Plan(11, 101, 1, 3), Plan(12, 102, 1, 2),
        Plan(21, 101, 2, 1),
        Plan(31, 101, 3, 4), Plan(32, 102, 3, 2), Plan(33, 103, 3, 1),
        Plan(41, 104, 4, 4),
    ]
    inputs = {
        "scores": {1: 492, 2: 491, 3: 590},
        "preferences": [FirstPreference(2, 101), FirstPreference(3, 103), FirstPreference(1, 101)],
        "qualifications": [
            SelfRecruitQualification(1, 101, 2, True),
            SelfRecruitQualification(2, 101, 1, True),
        ],
        "plans": plans,
    }

    result = calculate_first_batch(RULES, **inputs)

    assert result.admissions == (Admission(1, 11, 1),)
    assert {attempt.student_id: attempt.reason for attempt in result.attempts} == {
        1: Reason.ADMITTED, 2: Reason.BELOW_CITY_LINE, 3: Reason.NO_PLAN,
    }
    assert result.transfers == (Transfer(11, 31, 2), Transfer(12, 32, 2))
    assert result.remaining_quotas == {11: 0, 12: 0, 21: 1, 31: 6, 32: 4, 33: 1, 41: 4}
    assert calculate_first_batch(RULES, **inputs) == result
