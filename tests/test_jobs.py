"""Job store: dedupe, release, TTL and trimming."""

from __future__ import annotations

from app.jobs import JobStore


def test_active_job_is_reused_for_same_wallet():
    store = JobStore(clock=lambda: 100.0)
    first, reused_first = store.start("wallet-a")
    second, reused_second = store.start("wallet-a")

    assert reused_first is False
    assert reused_second is True
    assert first.id == second.id
    assert store.start("wallet-b")[0].id != first.id


def test_finished_job_releases_the_wallet():
    store = JobStore(clock=lambda: 100.0)
    first, _ = store.start("wallet-a")
    store.update(first.id, status="done", stage="done", percent=100, result={"ok": True})

    second, reused = store.start("wallet-a")

    assert reused is False
    assert second.id != first.id
    assert store.get(first.id).status == "done"


def test_expired_job_is_purged_after_ttl():
    now = [100.0]
    store = JobStore(ttl=10.0, clock=lambda: now[0])
    job, _ = store.start("wallet-a")
    store.update(job.id, status="done", percent=100)

    now[0] = 105.0
    assert store.get(job.id) is not None

    now[0] = 111.0
    assert store.get(job.id) is None


def test_update_clamps_percent_and_sets_timestamps():
    store = JobStore(clock=lambda: 100.0)
    job, _ = store.start("wallet-a")

    store.update(job.id, status="running", stage="candles", percent=150)

    assert job.percent == 100
    assert job.stage == "candles"
    assert job.status == "running"


def test_finished_jobs_are_trimmed():
    now = [100.0]
    store = JobStore(max_finished=2, clock=lambda: now[0])
    ids = []
    for index in range(4):
        job, _ = store.start(f"wallet-{index}")
        now[0] += 1
        store.update(job.id, status="done", percent=100)
        ids.append(job.id)

    assert store.get(ids[0]) is None
    assert store.get(ids[1]) is None
    assert store.get(ids[2]) is not None
    assert store.get(ids[3]) is not None
