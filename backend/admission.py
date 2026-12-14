"""投档业务计算。输入为经过校验的单次运行数据。"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Literal

from .contracts import RuleParameters


@dataclass(frozen=True, slots=True)
class FirstPreference:
    student_id: int
    target_school_id: int


@dataclass(frozen=True, slots=True)
class RankedPreference:
    student_id: int
    target_school_id: int
    pref_no: int


@dataclass(frozen=True, slots=True)
class StudentScore:
    total_score: int
    tie_no: int
    middle_school_id: int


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
    middle_school_id: int | None = None


class Reason(StrEnum):
    ADMITTED = "admitted"
    BELOW_CITY_LINE = "below_city_line"
    NO_PLAN = "no_plan"
    NO_QUALIFICATION = "no_qualification"
    NO_ALLOCATED_QUOTA = "no_allocated_quota"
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
    grade_group: int | None = None
    pref_no: int = 1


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

    transfers = _transfer_unused_seats(first_plans.values(), third_plans, balances)
    return BatchResult(tuple(admissions), tuple(attempts), balances, transfers)


def calculate_second_batch(
    rules: RuleParameters,
    *,
    students: Mapping[int, StudentScore],
    preferences: Iterable[RankedPreference],
    plans: Iterable[Plan],
    previously_admitted: Iterable[int],
) -> BatchResult:
    """从第一批结束时的余额开始计算第二批。

    输入已校验，每名考生有至多 3 个按 1 起连续编号的第二批志愿。
    前批已录取或低于全市控制线的考生不进入梯度队列。每轮同一子计划
    按总分降序、同分序号升序竞争，只能使用目标高中给所属初中的名额。
    """
    plan_snapshot = tuple(plans)
    result = _calculate_ranked_batch(
        2, rules, students=students, preferences=preferences,
        plans=plan_snapshot, previously_admitted=previously_admitted,
    )
    transfers = _transfer_unused_seats(
        (plan for plan in plan_snapshot if plan.batch == 2),
        {plan.school_id: plan for plan in plan_snapshot if plan.batch == 3},
        result.remaining_quotas,
    )
    return replace(result, transfers=transfers)


def calculate_unified_batch(
    rules: RuleParameters,
    *,
    batch: Literal[3, 4],
    students: Mapping[int, StudentScore],
    preferences: Iterable[RankedPreference],
    plans: Iterable[Plan],
    previously_admitted: Iterable[int],
) -> BatchResult:
    """使用前批结束时的计划余额计算指定的统招批次。

    志愿属于当前批次且每名考生至多填报 6 个。当前批次按高中使用名额，
    执行全市最低控制线。前批已录取的考生退出投档，其他批次余额原样返回。
    """
    if batch not in (3, 4):
        raise ValueError("统招批次须为第三批或第四批。")
    return _calculate_ranked_batch(
        batch, rules, students=students, preferences=preferences,
        plans=plans, previously_admitted=previously_admitted,
    )


def _calculate_ranked_batch(
    batch: Literal[2, 3, 4],
    rules: RuleParameters,
    *,
    students: Mapping[int, StudentScore],
    preferences: Iterable[RankedPreference],
    plans: Iterable[Plan],
    previously_admitted: Iterable[int],
) -> BatchResult:
    use_allocations = batch == 2
    admitted_students = set(previously_admitted)
    balances: dict[int, int] = {}
    plans_by_target: dict[tuple[int, int | None], Plan] = {}
    for plan in plans:
        balances[plan.plan_id] = plan.remaining_quota
        if plan.batch != batch:
            continue
        if use_allocations and plan.middle_school_id is None:
            raise ValueError(f"第二批计划 {plan.plan_id} 缺少所属初中。")
        middle_school_id = plan.middle_school_id if use_allocations else None
        plans_by_target[(plan.school_id, middle_school_id)] = plan

    rounds: dict[tuple[int, int], list[RankedPreference]] = defaultdict(list)
    for preference in preferences:
        if preference.student_id in admitted_students:
            continue
        score = students[preference.student_id].total_score
        if score >= rules.minimum_score:
            rounds[(_grade_group(rules, score), preference.pref_no)].append(preference)

    admissions: list[Admission] = []
    attempts: list[Attempt] = []
    plan_orders: Counter[int] = Counter()
    missing_plan_reason = Reason.NO_ALLOCATED_QUOTA if use_allocations else Reason.NO_PLAN
    for (grade_group, pref_no), choices in sorted(rounds.items()):
        queues: dict[Plan, list[int]] = defaultdict(list)
        missing_plans: list[tuple[int, int]] = []
        for choice in choices:
            student_id = choice.student_id
            if student_id in admitted_students:
                continue
            middle_school_id = students[student_id].middle_school_id if use_allocations else None
            plan = plans_by_target.get((choice.target_school_id, middle_school_id))
            if plan is None:
                missing_plans.append((choice.target_school_id, student_id))
                continue
            queues[plan].append(student_id)

        for plan, candidates in sorted(queues.items(), key=lambda item: item[0].plan_id):
            plan_id = plan.plan_id
            line = plan.plan_control_line if use_allocations else None
            candidates.sort(key=lambda student_id: (
                -students[student_id].total_score, students[student_id].tie_no,
            ))
            for student_id in candidates:
                before = balances[plan_id]
                if line is not None and students[student_id].total_score < line:
                    reason = Reason.BELOW_PLAN_LINE
                elif before == 0:
                    reason = Reason.PLAN_FULL
                else:
                    reason = Reason.ADMITTED
                    balances[plan_id] -= 1
                    admitted_students.add(student_id)
                    plan_orders[plan_id] += 1
                    admissions.append(Admission(student_id, plan_id, plan_orders[plan_id], pref_no))
                attempts.append(Attempt(
                    student_id, plan.school_id, plan_id, reason,
                    before, balances[plan_id], grade_group, pref_no,
                ))

        for school_id, student_id in sorted(missing_plans):
            attempts.append(Attempt(
                student_id, school_id, None, missing_plan_reason,
                None, None, grade_group, pref_no,
            ))

    return BatchResult(tuple(admissions), tuple(attempts), balances, ())


def _grade_group(rules: RuleParameters, score: int) -> int:
    if score >= rules.first_gradient:
        return 1
    return 2 + (rules.first_gradient - 1 - score) // rules.gradient_step


def _transfer_unused_seats(
    sources: Iterable[Plan], third_plans: Mapping[int, Plan], balances: dict[int, int],
) -> tuple[Transfer, ...]:
    transfers: list[Transfer] = []
    for source in sorted(sources, key=lambda plan: (plan.school_id, plan.plan_id)):
        amount = balances[source.plan_id]
        if amount == 0:
            continue
        target = third_plans.get(source.school_id)
        if target is None:
            raise ValueError(f"高中 {source.school_id} 缺少第三批计划，无法结转第 {source.batch} 批名额。")
        balances[source.plan_id] = 0
        balances[target.plan_id] += amount
        transfers.append(Transfer(source.plan_id, target.plan_id, amount))

    return tuple(transfers)
