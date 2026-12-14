"""按批次组织纯投档计算和持久化。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from .admission import (
    BatchResult,
    FirstPreference,
    Plan,
    RankedPreference,
    SelfRecruitQualification,
    StudentScore,
    calculate_first_batch,
    calculate_second_batch,
    calculate_unified_batch,
)
from .contracts import RuleParameters

Batch = Literal[1, 2, 3, 4]
BATCHES: tuple[Batch, ...] = (1, 2, 3, 4)


class RunNotFound(Exception):
    """指定的输入版本或运行不存在。"""


class RunConflict(Exception):
    """请求与已经保存的运行约定或批次进度冲突。"""


@dataclass(frozen=True, slots=True)
class BatchInput:
    rules: RuleParameters
    students: dict[int, StudentScore]
    preferences: tuple[RankedPreference, ...]
    plans: tuple[Plan, ...]
    previously_admitted: frozenset[int]
    qualifications: tuple[SelfRecruitQualification, ...]


@dataclass(frozen=True, slots=True)
class BatchProgress:
    batch: Batch
    admitted_count: int
    attempt_count: int
    transferred_count: int


class BatchStore(Protocol):
    def calculate_and_commit(
        self, run_id: str, batch: Batch, calculate: Callable[[Batch, BatchInput], BatchResult],
    ) -> BatchProgress: ...


class AdmissionService:
    def __init__(self, store: BatchStore):
        self.store = store

    def execute_batch(self, run_id: str, batch: Batch) -> BatchProgress:
        if type(batch) is not int or batch not in BATCHES:
            raise ValueError("批次须为 1 至 4。")
        return self.store.calculate_and_commit(run_id, batch, _calculate)

    def execute_full(self, run_id: str) -> tuple[BatchProgress, ...]:
        return tuple(self.execute_batch(run_id, batch) for batch in BATCHES)


def _calculate(batch: Batch, data: BatchInput) -> BatchResult:
    if batch == 1:
        return calculate_first_batch(
            data.rules,
            scores={student_id: student.total_score for student_id, student in data.students.items()},
            preferences=(
                FirstPreference(pref.student_id, pref.target_school_id) for pref in data.preferences
            ),
            qualifications=data.qualifications,
            plans=data.plans,
        )
    if batch == 2:
        return calculate_second_batch(
            data.rules, students=data.students, preferences=data.preferences,
            plans=data.plans, previously_admitted=data.previously_admitted,
        )
    return calculate_unified_batch(
        data.rules, batch=batch, students=data.students, preferences=data.preferences,
        plans=data.plans, previously_admitted=data.previously_admitted,
    )
