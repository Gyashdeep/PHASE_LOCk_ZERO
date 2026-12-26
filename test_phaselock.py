import json
import time
from app.coordinator import LeaseStore


def test_idempotent_retry_no_double_commit() -> None:
    store = LeaseStore()
    payload = json.dumps({"task_id": "t1", "agent_from": "router", "agent_to": "critic", "confidence": 0.9, "summary": "ok"})
    r1 = store.process_handoff("idem-1", "w1", payload)
    r2 = store.process_handoff("idem-1", "w2", payload)
    assert r1["status"] == "committed"
    assert r2["status"] == "deduplicated"
    assert len(store.committed) == 1


def test_worker_crash_lease_expires_and_replays() -> None:
    store = LeaseStore()
    assert store.acquire_lease("lock:t2", "w_crashed", ttl_seconds=0.05) is True
    time.sleep(0.07)
    assert store.acquire_lease("lock:t2", "w_recovery", ttl_seconds=1.0) is True


def test_schema_drift_quarantined_to_dlq() -> None:
    store = LeaseStore()
    drifted = '{"task_id":"t3","agent_from":"a","agent_to":"b","confidence":0.8,"summary":"ok","extra_field":true}'
    res = store.process_handoff("idem-3", "w1", drifted)
    assert res["status"] == "dlq"
    assert len(store.dlq) == 1
    assert "t3" not in store.committed
