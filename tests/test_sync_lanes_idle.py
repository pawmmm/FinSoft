"""Idle sync lanes sleep: a wake (a job queued or resumed) rouses each lane once, never into a busy loop."""
import os
import sqlite3
import threading
import time

from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService, JobInput, SourceInput


class Jobs:
    """A repository with no open jobs that counts how often a lane looks."""
    def __init__(self):
        self.looks = 0

    def open_jobs(self):
        self.looks += 1
        return []


def test_an_idle_lane_sleeps_after_a_wake():
    repo = Jobs()
    service = IngestionService(repo, credentials=object())
    service.lanes = {"infura"}
    lane = threading.Thread(target=service._run, args=("infura",), daemon=True)
    lane.start()
    time.sleep(0.2)
    service.wake()                                   # a job was queued (and taken by another lane)
    time.sleep(1)
    looks = repo.looks
    service.stop_event.set(); service.wake()
    lane.join(timeout=5)
    assert not lane.is_alive()
    assert looks == 2                                # the first look and one after the wake; never thousands


def test_a_wake_during_a_look_is_not_lost():
    service = IngestionService(Jobs(), credentials=object())
    seen = service.wakes
    service.wake()
    started = time.monotonic()
    service._idle(seen)                              # the wake came after the look began: no sleep
    assert time.monotonic() - started < 0.5


def test_an_idle_lane_never_looks_on_its_own():
    """Work is queued through the service, which wakes the lanes. A separate worker process sets ``poll``."""
    for poll, expected in ((None, range(1, 2)), (0.2, range(3, 100))):
        repo = Jobs()
        service = IngestionService(repo, credentials=object())
        service.lanes, service.poll = {"infura"}, poll
        lane = threading.Thread(target=service._run, args=("infura",), daemon=True)
        lane.start()
        time.sleep(2.5 if poll is None else 1)
        looks = repo.looks
        service.stop_event.set(); service.wake()
        lane.join(timeout=5)
        assert not lane.is_alive() and looks in expected


def store_with_lanes(tmp_path):
    service = IngestionService(IngestionRepository(tmp_path / "sync.sqlite"), credentials=object())
    for provider, address in (("solana", "11111111111111111111111111111111"), ("infura", "0x" + "1" * 40)):
        config = {"address": address, **({"network": "ethereum"} if provider == "infura" else {})}
        service.create_source(SourceInput(label=provider, provider=provider, config=config))
    return service


def test_the_store_stays_open_while_lanes_run(tmp_path):
    """SQLite deletes and remakes the write-ahead log whenever the last connection closes."""
    service = store_with_lanes(tmp_path)
    repo, wal = service.repository, str(tmp_path / "sync.sqlite-wal")
    for _ in range(2):                               # and again after a stop
        service.start()
        assert service.worker_status == "running" and len(service.threads) >= 3
        inode = os.stat(wal).st_ino
        for _ in range(20):
            service.wake()
            repo.open_jobs()
            time.sleep(0.01)
            assert os.stat(wal).st_ino == inode
        repo.add_credential("Key", "infura")         # writing and emptying the log still work
        db = sqlite3.connect(repo.path)
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        db.close()
        assert os.stat(wal).st_ino == inode
        service.stop()
        assert service.keeper is None and service.lock_file is None and not os.path.exists(wal)


def test_a_finished_job_is_announced(tmp_path, monkeypatch):
    service = store_with_lanes(tmp_path)
    finished, stepped = threading.Event(), []
    open_when_told = []

    def step(job_id):
        stepped.append(job_id)
        if len(stepped) == 2:                        # its second page is refused: the job is held
            service.repository.fail(job_id, "prepare", IngestionError("provider_error", "Held"), [])

    def over():
        open_when_told.append(service.repository.open_jobs())
        finished.set()
    monkeypatch.setattr(service, "step", step)
    service.on_finished = over
    service.start()
    source = next(s for s in service.repository.sources() if s["provider"] == "solana")
    service.create_job(source["id"], JobInput(mode="backfill"))
    try:
        assert finished.wait(5)
        assert len(stepped) == 2 and open_when_told == [[]]    # once, when the job was no longer open
    finally:
        service.stop()
