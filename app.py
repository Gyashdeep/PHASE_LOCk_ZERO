import json
import time
from typing import Any
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator


class HandoffPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")  # Rejects additionalProperties drift

    task_id: str
    agent_from: str
    agent_to: str
    confidence: float
    summary: str

    @field_validator("confidence")
    @classmethod
    def check_conf(cls, v: float) -> float:
        if not (0.0 <= v <= 1.0):
            raise ValueError("confidence out of range")
        return v


class LeaseStore:
    """Drop-in Redis lease/idempotency adapter (use redis.asyncio in prod)."""

    def __init__(self) -> None:
        self._leases: dict[str, tuple[str, float]] = {}
        self._idempotency: dict[str, dict[str, Any]] = {}
        self.dlq: list[dict[str, Any]] = []
        self.committed: dict[str, dict[str, Any]] = {}

    def acquire_lease(self, key: str, owner: str, ttl_seconds: float = 2.0) -> bool:
        now = time.monotonic()
        cur = self._leases.get(key)
        if cur is None or cur[1] <= now:
            self._leases[key] = (owner, now + ttl_seconds)
            return True
        return cur[0] == owner

    def release_lease(self, key: str, owner: str) -> None:
        cur = self._leases.get(key)
        if cur and cur[0] == owner:
            del self._leases[key]

    def process_handoff(self, idempotency_key: str, worker_id: str, raw_payload: str, ttl_seconds: float = 2.0) -> dict[str, Any]:
        if idempotency_key in self._idempotency:
            return {"status": "deduplicated", "result": self._idempotency[idempotency_key]}

        lock_key = f"lock:{idempotency_key}"
        if not self.acquire_lease(lock_key, worker_id, ttl_seconds=ttl_seconds):
            return {"status": "locked", "worker_id": worker_id}

        try:
            parsed = json.loads(raw_payload)
            validated = HandoffPayload.model_validate(parsed)
        except (json.JSONDecodeError, ValidationError) as exc:
            # Quarantine to DLQ instead of silent regex repair
            record = {"idempotency_key": idempotency_key, "worker_id": worker_id, "reason": str(exc), "raw": raw_payload}
            self.dlq.append(record)
            self._idempotency[idempotency_key] = {"status": "dlq"}
            return {"status": "dlq", "reason": str(exc)}

        result = {"status": "committed", "task_id": validated.task_id, "agent_to": validated.agent_to}
        self.committed[validated.task_id] = validated.model_dump()
        self._idempotency[idempotency_key] = result
        self.release_lease(lock_key, worker_id)
        return result
