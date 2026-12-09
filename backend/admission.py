"""投档业务计算。输入为经过校验的单次运行数据。"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from .contracts import RuleParameters


@dataclass(frozen=True, slots=True)
class FirstPreference:
    student_id: int
    target_school_id: int


@dataclass(frozen=True, slots=True)
class SelfRecruitQualification:
    student_id: int
    school_id: int
    rank_no: int
    valid: bool


@dataclass(frozen=True, slots=True)
class Plan:
    plan_id: int
    school_id: int
    batch: int
    remaining_quota: int
    plan_control_line: int | None = None


class Reason(StrEnum):
    ADMITTED = "admitted"
    BELOW_CITY_LINE = "below_city_line"
    NO_PLAN = "no_plan"
    NO_QUALIFICATION = "no_qualification"
    BELOW_PLAN_LINE = "below_plan_line"
    PLAN_FULL = "plan_full"


@dataclass(frozen=True, slots=True)
class Attempt:
    student_id: int
    school_id: int
    plan_id: int | None
    reason: Reason
    balance_before: int | None
    balance_after: int | None


@dataclass(frozen=True, slots=True)
class Admission:
    student_id: int
    plan_id: int
    admit_order: int
    pref_no: int = 1


@dataclass(frozen=True, slots=True)
class Transfer:
    from_plan_id: int
    to_plan_id: int
    amount: int


@dataclass(frozen=True, slots=True)
class BatchResult:
    admissions: tuple[Admission, ...]
    attempts: tuple[Attempt, ...]
    remaining_quotas: dict[int, int]
    transfers: tuple[Transfer, ...]


def calculate_first_batch(
    rules: RuleParameters,
    *,
    scores: Mapping[int, int],
    preferences: Iterable[FirstPreference],
    qualifications: Iterable[SelfRecruitQualification],
    plans: Iterable[Plan],
) -> BatchResult:
    """计算第一批录取和结转。未填第一批志愿的考生不会进入处理队列。

    输入包含已校验的第一批志愿和本次运行的计划余额。每人至多一个第一批
    志愿，同一高中同一批次只有一个第一批或第三批计划。输出顺序固定，
    同一计划内按实际录取顺序从 1 编号。计算不修改输入余额。
    """
    first_plans: dict[int, Plan] = {}
    third_plans: dict[int, Plan] = {}
    balances: dict[int, int] = {}
    for plan in plans:
        balances[plan.plan_id] = plan.remaining_quota
        if plan.batch == 1:
            first_plans[plan.school_id] = plan
        elif plan.batch == 3:
            third_plans[plan.school_id] = plan

    ranks = {
        (qualification.student_id, qualification.school_id): qualification.rank_no
        for qualification in qualifications
        if qualification.valid
    }
    applicants: dict[int, list[int]] = defaultdict(list)
    for preference in preferences:
        applicants[preference.target_school_id].append(preference.student_id)

    attempts: list[Attempt] = []
    admissions: list[Admission] = []
    for school_id, student_ids in sorted(applicants.items()):
        plan = first_plans.get(school_id)
        plan_id = plan.plan_id if plan else None
        balance = balances[plan_id] if plan_id is not None else None
        line = rules.minimum_score
        if plan is not None and plan.plan_control_line is not None:
            line = max(line, plan.plan_control_line)

        eligible: list[tuple[int, int]] = []
        for student_id in sorted(student_ids):
            score = scores[student_id]
            rank = ranks.get((student_id, school_id))
            if score < rules.minimum_score:
                reason = Reason.BELOW_CITY_LINE
            elif plan_id is None:
                reason = Reason.NO_PLAN
            elif rank is None:
                reason = Reason.NO_QUALIFICATION
            elif score < line:
                reason = Reason.BELOW_PLAN_LINE
            else:
                eligible.append((rank, student_id))
                continue
            attempts.append(Attempt(student_id, school_id, plan_id, reason, balance, balance))

        if plan_id is None:
            continue
        admit_order = 0
        for _, student_id in sorted(eligible):
            before = balances[plan_id]
            if before == 0:
                attempts.append(Attempt(student_id, school_id, plan_id, Reason.PLAN_FULL, 0, 0))
                continue
            admit_order += 1
            balances[plan_id] -= 1
            admissions.append(Admission(student_id, plan_id, admit_order))
            attempts.append(
                Attempt(student_id, school_id, plan_id, Reason.ADMITTED, before, balances[plan_id])
            )

    transfers: list[Transfer] = []
    for school_id, source in sorted(first_plans.items()):
        amount = balances[source.plan_id]
        if amount == 0:
            continue
        target = third_plans.get(school_id)
        if target is None:
            raise ValueError(f"高中 {school_id} 缺少第三批计划，无法结转第一批名额。")
        balances[source.plan_id] = 0
        balances[target.plan_id] += amount
        transfers.append(Transfer(source.plan_id, target.plan_id, amount))

    return BatchResult(tuple(admissions), tuple(attempts), balances, tuple(transfers))
