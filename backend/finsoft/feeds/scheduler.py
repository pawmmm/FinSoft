"""The schedule: once a day at 5 AM (the server's local time) a change check of every wallet (only wallets
that moved sync) and banks, cards, loans and brokerages (Plaid); a full wallet round weekly at 5 AM; prices
every 4 hours. The feed (classification) has no schedule: it runs at start and after something that can give
it work (``wake``: a sync job is over, another task ran, the books were changed through the app), at most once a
minute. Between tasks the loop only compares the clock with the times it already knows; it opens no file. Runs in the
worker (``finsoft worker``, or inside ``serve`` when the worker is embedded). The last run of each task is kept in the ledger setting ``feed_schedule`` so a restart does not
repeat work early."""

import json
import threading
import re
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from ..ledger import store

def redact(text):
    """Remove anything that can be a credential from a message: key path segments and query strings."""
    text = re.sub(r"(/v[0-9]+/)[A-Za-z0-9_\-]{12,}", r"\1…", str(text))
    text = re.sub(r"\?[^\s'\"]*", "?…", text)
    return re.sub(r"\b[A-Za-z0-9_\-]{32,}\b", "…", text)[:300]


EVERY = {"prices": timedelta(hours=4)}
FEED_GAP = timedelta(minutes=1)                  # the feed runs after a wake, at most this often
AT = time(5, 0)                                  # transactions sync once a day at this local time
DAILY_AT = ("history", "banks", "exchanges")
WEEKLY_AT = ("history_full",)


def next_at(last, at, tz, days=1):
    """The first ``at`` (local time in ``tz``) at least ``days - 1`` days after ``last`` and later than it."""
    local = last.astimezone(tz) + timedelta(days=days - 1)
    candidate = datetime.combine(local.date(), at, tz)
    return candidate if candidate > local else candidate + timedelta(days=1)


class Scheduler:
    def __init__(self, ledger_path, engine, prices, sync_service, clock=None, tick=30, checks=None, banks=None, tz=None, at=AT,
                 exchanges=None):
        self.ledger_path, self.engine, self.prices, self.sync = ledger_path, engine, prices, sync_service
        self.checks, self.banks, self.exchanges = checks, banks, exchanges
        self.tz = tz or datetime.now().astimezone().tzinfo   # the server's local time
        self.at = at
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.tick, self.stop_event, self.thread = tick, threading.Event(), None
        self.wanted = threading.Event()              # something may have given the feed work
        self.wanted.set()                            # what arrived while FinSoft was not running
        self.poll = False                            # the app is another process: nothing wakes the feed, so look every minute
        self._known = None                           # the last runs, read once: only this scheduler writes them
        self.status = {"running": False, "last": {}, "errors": {}}

    def wake(self):
        """Something may have given the feed work: run it at the next tick (at most once a minute)."""
        self.wanted.set()

    def _state(self):
        if self._known is None:
            self._known = self._read_state()
        return dict(self._known)

    def _read_state(self):
        db = store.connect(self.ledger_path, readonly=True)
        try:
            row = db.execute("SELECT value FROM settings WHERE name = 'feed_schedule'").fetchone()
            return json.loads(row[0]) if row else {}
        finally:
            db.close()

    def _save(self, state):
        db = store.connect(self.ledger_path)
        try:
            with db:
                db.execute("INSERT INTO settings VALUES ('feed_schedule', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (json.dumps(state),))
            self._known = dict(state)
        finally:
            db.close()

    def queue_history(self):
        """Queue an incremental sync for every wallet source that has no job running."""
        from ..ingestion.service import JobInput
        queued = 0
        db, sync = self.engine._open(), self.engine._sync()
        try:
            sources = self.engine._sources(sync, self.engine._context(db))
            db.rollback()
        finally:
            db.close()
            sync.close()
        for source in sources:
            try:
                self.sync.create_job(source["id"], JobInput(mode="incremental"))
                queued += 1
            except Exception:                      # a job already open, credentials missing, …: retried next time
                continue
        return {"queued": queued}

    def due(self, now=None):
        now = now or self.clock()
        state = self._state()
        out = [task for task, every in EVERY.items()
               if not state.get(task) or datetime.fromisoformat(state[task]) + every <= now]
        for task in DAILY_AT + WEEKLY_AT:
            days = 7 if task in WEEKLY_AT else 1
            if not state.get(task) or next_at(datetime.fromisoformat(state[task]), self.at, self.tz, days) <= now:
                out.append(task)
        if self._feed_due(state, now):
            out.append("feed")
        return out

    def _feed_due(self, state, now):
        return (self.poll or self.wanted.is_set()) and (
            not state.get("feed") or datetime.fromisoformat(state["feed"]) + FEED_GAP <= now)

    def run_due(self):
        now = self.clock()
        state = self._state()
        done = {}
        due = self.due(now)
        if "history_full" not in state:            # the first round counts as the full one
            state["history_full"] = now.isoformat()
            due = [t for t in due if t != "history_full"]
        if "history_full" in due and "history" in due:
            due.remove("history")                  # the full round covers it
            state["history"] = now.isoformat()

        def run(task):
            try:
                if task == "history":
                    done[task] = self.checks.run() if self.checks else self.queue_history()
                elif task == "history_full":
                    done[task] = self.checks.run(full=True) if self.checks else self.queue_history()
                elif task == "banks":
                    done[task] = self.banks.run() if self.banks else {"skipped": "no bank feed"}
                elif task == "exchanges":
                    done[task] = self.exchanges.run() if self.exchanges else {"skipped": "no exchange feed"}
                elif task == "prices":
                    done[task] = self.prices.run()
                else:
                    self.wanted.clear()            # before it reads: a wake during the run is not lost
                    done[task] = self.engine.run()
                state[task] = now.isoformat()
                self.status["errors"].pop(task, None)
            except Exception as error:             # recorded and retried at the next tick
                if task == "feed":
                    self.wake()
                # messages and tracebacks of HTTP errors can carry a URL with an API key: keep them out
                self.status["errors"][task] = redact(f"{type(error).__name__}: {error}")
                print(f"FinSoft schedule: {task} failed: {self.status['errors'][task]}", flush=True)

        for task in due:
            if task != "feed":
                run(task)
        if self.wanted.is_set() and hasattr(self.checks, "continue_tokens"):     # a sync may just be over
            try:
                self.checks.continue_tokens()
                self.status["errors"].pop("tokens", None)
            except Exception as error:             # tried again at the next wake
                self.status["errors"]["tokens"] = redact(f"{type(error).__name__}: {error}")
        if done:                                   # these tasks may have given the feed work
            self.wake()
        if "feed" in due or self._feed_due(state, now):
            run("feed")                            # last, so it reads what the others brought
        suggester = getattr(self.banks, "suggester", None)
        if "feed" in done and suggester is not None:   # AI suggestions for questions asked since (any feed, any answer)
            try:
                made = suggester.fill()
                if made:
                    done["suggestions"] = made
                    if made.get("errors") and not made.get("paused"):
                        self.wake()                # OpenAI did not answer: try again with the next feed
                self.status["errors"].pop("suggestions", None)
            except Exception as error:
                self.status["errors"]["suggestions"] = redact(f"{type(error).__name__}: {error}")
                print(f"FinSoft schedule: suggestions failed: {self.status['errors']['suggestions']}", flush=True)
        if done:
            self._save(state)
            self.status["last"].update({k: {"at": now.isoformat(), "result": v} for k, v in done.items()})
        return done

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.status["running"] = True
        self.thread = threading.Thread(target=self._loop, name="finsoft-schedule", daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.stop_event.is_set():
            if Path(self.ledger_path).exists():      # a new installation has none until it is set up
                try:
                    self.run_due()
                except Exception as error:           # the schedule never dies on one failure (e.g. a locked database)
                    print(f"FinSoft schedule: {type(error).__name__}", flush=True)
            self.stop_event.wait(self.tick)
        self.status["running"] = False

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=30)
