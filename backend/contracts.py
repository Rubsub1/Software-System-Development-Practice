"""描述一次投档运行使用的数据版本和规则。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class RuleParameters:
    """固定同一次运行的控制线、第一梯度线和梯度间隔。"""

    minimum_score: int
    first_gradient: int
    gradient_step: int = 40

    def __post_init__(self) -> None:
        values = (self.minimum_score, self.first_gradient, self.gradient_step)
        if any(type(value) is not int for value in values):
            raise ValueError("控制线、第一梯度线和梯度间隔必须是整数。")
        if not 0 <= self.minimum_score <= self.first_gradient <= 810:
            raise ValueError("分数线须满足 0 ≤ L ≤ G1 ≤ 810。")
        if self.gradient_step <= 0:
            raise ValueError("梯度间隔 Δ 必须大于 0。")


@dataclass(frozen=True)
class RunRequest:
    """将一次运行关联到固定的数据版本和规则。"""

    run_id: str
    data_version: str
    rules: RuleParameters
