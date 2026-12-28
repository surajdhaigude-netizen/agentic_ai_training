from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time
from typing import Literal

TrustLevel = Literal[
    "user_stated",
    "episodic_summary",
    "verified_sql",
    "authoritative_doc",
]

TRUST_RANK: dict[TrustLevel, int] = {
    "user_stated": 0,
    "episodic_summary": 1,
    "verified_sql": 2,
    "authoritative_doc": 3,
}


@dataclass
class MemoryRecord:
    key: str
    value: str
    trust: TrustLevel
    source: str
    updated_at: float = field(default_factory=time.time)
    ttl_seconds: float | None = None

    def is_expired(self, now: float | None = None) -> bool:
        if self.ttl_seconds is None:
            return False
        current = time.time() if now is None else now
        return (current - self.updated_at) > self.ttl_seconds


class TieredMemoryStore:
    """Separates trust-ranked semantic facts from bounded episodic logs."""

    def __init__(self, path: Path, *, max_episodes: int = 20) -> None:
        self.path = Path(path)
        self.max_episodes = max_episodes
        self.semantic: dict[str, MemoryRecord] = {}
        self.episodic: list[MemoryRecord] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.semantic = {
            key: MemoryRecord(**payload)
            for key, payload in raw.get("semantic", {}).items()
        }
        self.episodic = [
            MemoryRecord(**payload)
            for payload in raw.get("episodic", [])
        ]
        self.prune_expired()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "semantic": {k: v.__dict__ for k, v in self.semantic.items()},
            "episodic": [v.__dict__ for v in self.episodic[-self.max_episodes :]],
        }
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.path)

    def prune_expired(self, now: float | None = None) -> int:
        expired_keys = [k for k, rec in self.semantic.items() if rec.is_expired(now)]
        for k in expired_keys:
            del self.semantic[k]
        return len(expired_keys)

    def upsert_semantic(
        self,
        *,
        key: str,
        value: str,
        trust: TrustLevel,
        source: str,
        ttl_seconds: float | None = None,
        force: bool = False,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """Insert or update a semantic fact if trust rank allows.

        Returns (applied, reason).
        """
        current = time.time() if now is None else now
        existing = self.semantic.get(key)

        if existing is not None and not force:
            if existing.is_expired(current):
                pass
            elif TRUST_RANK[trust] < TRUST_RANK[existing.trust]:
                return (
                    False,
                    f"rejected_lower_trust({trust}<{existing.trust})",
                )
            elif TRUST_RANK[trust] == TRUST_RANK[existing.trust] and existing.value == value:
                existing.updated_at = current
                if ttl_seconds is not None:
                    existing.ttl_seconds = ttl_seconds
                self.save()
                return (False, "deduplicated_same_value")

        self.semantic[key] = MemoryRecord(
            key=key,
            value=value,
            trust=trust,
            source=source,
            updated_at=current,
            ttl_seconds=ttl_seconds,
        )
        self.save()
        return (True, "upserted")

    def ranked_semantic(self, *, include_expired: bool = False) -> list[MemoryRecord]:
        now = time.time()
        records = [
            rec
            for rec in self.semantic.values()
            if include_expired or not rec.is_expired(now)
        ]
        return sorted(
            records,
            key=lambda r: (TRUST_RANK[r.trust], r.updated_at),
            reverse=True,
        )

    def append_episode(self, summary: str, *, source: str = "triage_run") -> MemoryRecord:
        record = MemoryRecord(
            key=f"ep_{len(self.episodic) + 1}",
            value=summary,
            trust="episodic_summary",
            source=source,
        )
        self.episodic.append(record)
        if len(self.episodic) > self.max_episodes:
            self.episodic = self.episodic[-self.max_episodes :]
        self.save()
        return record


def _run_verification_test() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store_path = Path(tmp) / ".state" / "memory.json"
        store = TieredMemoryStore(store_path, max_episodes=3)

        # 1. Authoritative doc beats later user_stated claim.
        ok, reason = store.upsert_semantic(
            key="sla_policy",
            value="Enterprise accounts get priority SLA review.",
            trust="authoritative_doc",
            source="docs://refund-policy.md",
        )
        assert ok and reason == "upserted"

        blocked, reason = store.upsert_semantic(
            key="sla_policy",
            value="All accounts get 5-minute SLA guarantees.",
            trust="user_stated",
            source="chat_turn_2",
        )
        assert not blocked and "rejected_lower_trust" in reason

        # 2. Deduplication at same trust level.
        dup, reason = store.upsert_semantic(
            key="sla_policy",
            value="Enterprise accounts get priority SLA review.",
            trust="authoritative_doc",
            source="docs://refund-policy.md",
        )
        assert not dup and reason == "deduplicated_same_value"

        # 3. TTL expiration allows refresh.
        t0 = 1_700_000_000.0
        store.upsert_semantic(
            key="temp_incident_note",
            value="Investigating webhook retries",
            trust="verified_sql",
            source="tickets",
            ttl_seconds=60.0,
            now=t0,
        )
        assert store.semantic["temp_incident_note"].is_expired(t0 + 30.0) is False
        assert store.semantic["temp_incident_note"].is_expired(t0 + 120.0) is True

        # 4. Episodic log bounds to max_episodes.
        for i in range(5):
            store.append_episode(f"Run {i} completed", source="test")
        assert len(store.episodic) == 3
        assert store.episodic[0].value == "Run 2 completed"

        # 5. Reload persistence & trust ranking.
        reloaded = TieredMemoryStore(store_path, max_episodes=3)
        reloaded.upsert_semantic(
            key="ticket_count",
            value="2 open tickets",
            trust="verified_sql",
            source="query_readonly_sql",
        )
        ranked = reloaded.ranked_semantic()
        assert [r.key for r in ranked] == ["sla_policy", "ticket_count"]

    print("memory_store verification passed.")


if __name__ == "__main__":
    _run_verification_test()