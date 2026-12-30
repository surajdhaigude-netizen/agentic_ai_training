from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ModelPricing:
    input_per_1m_usd: float
    output_per_1m_usd: float


# Approximate per-1M token rates for budget accounting (override via env/config in prod).
PRICING: dict[str, ModelPricing] = {
    "claude-haiku-5-5": ModelPricing(0.80, 4.00),
    "claude-sonnet-5-5": ModelPricing(3.00, 15.00),
    "claude-sonnet-5-6": ModelPricing(3.00, 15.00),
    "mock-local": ModelPricing(0.0, 0.0),
}


@dataclass
class BudgetPolicy:
    max_total_tokens: int = 25_000
    max_cost_usd: float = 0.50
    max_steps: int = 8
    max_parallel_searches: int = 3


@dataclass
class CostLedger:
    policy: BudgetPolicy
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    steps: int = 0
    by_agent: dict[str, dict[str, float]] = field(default_factory=dict)

    def record(self, agent: str, model: str, in_tok: int, out_tok: int) -> None:
        rates = PRICING.get(model, PRICING["claude-sonnet-5-6"])
        call_cost = (in_tok / 1_000_000) * rates.input_per_1m_usd + (
            out_tok / 1_000_000
        ) * rates.output_per_1m_usd
        self.input_tokens += in_tok
        self.output_tokens += out_tok
        self.cost_usd += call_cost
        self.steps += 1
        bucket = self.by_agent.setdefault(
            agent, {"calls": 0.0, "input_tokens": 0.0, "output_tokens": 0.0, "cost_usd": 0.0}
        )
        bucket["calls"] += 1.0
        bucket["input_tokens"] += float(in_tok)
        bucket["output_tokens"] += float(out_tok)
        bucket["cost_usd"] += call_cost

    def check_cap(self) -> str | None:
        total = self.input_tokens + self.output_tokens
        if total > self.policy.max_total_tokens:
            return f"token_budget_exceeded:{total}>{self.policy.max_total_tokens}"
        if self.cost_usd > self.policy.max_cost_usd:
            return f"cost_budget_exceeded:{self.cost_usd:.4f}>{self.policy.max_cost_usd:.4f}"
        if self.steps > self.policy.max_steps:
            return f"step_budget_exceeded:{self.steps}>{self.policy.max_steps}"
        return None