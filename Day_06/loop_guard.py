from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any


def _fingerprint(agent: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps({"agent": agent, "payload": payload}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


@dataclass
class LoopGuard:
    max_repeats: int = 2
    history: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def check_and_record(self, agent: str, payload: dict[str, Any]) -> str | None:
        fp = _fingerprint(agent, payload)
        self.counts[fp] = self.counts.get(fp, 0) + 1
        self.history.append(fp)

        if self.counts[fp] > self.max_repeats:
            return f"repeat_loop:{agent}:{fp}"

        # Detect A -> B -> A -> B ping-pong cycles
        if len(self.history) >= 4:
            a, b, c, d = self.history[-4:]
            if a == c and b == d and a != b:
                return f"ping_pong_loop:{a}<->{b}"
        return None