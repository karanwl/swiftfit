

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from app.core.logging import setup_logging
from app.core.config import get_settings, validate_runtime_settings

setup_logging()
validate_runtime_settings()

from app.db import SessionLocal  # noqa: E402
from app.models.tables import AgentRun  # noqa: E402
from app.services.metering import usage
from app.services.jobs import job_intent_cache
from app.services.runs import (
    quiet_hours,
    run_checkpoint,
    run_dispatch,
    run_lanes,
    work_queue,
)
from app.services.machine_role import may_run_queued_work  # noqa: E402

logger = logging.getLogger(__name__)

#: Set by SIGTERM. Every loop checks it between claims, so a deploy drains
#: rather than severs: in-flight runs finish, no new ones are taken.
_stopping = threading.Event()

#: How many runs this process is executing right now. The lite reaper only
#: ticks while this is above zero, so an idle lite process issues no queries.
_in_flight = 0
_in_flight_lock = threading.Lock()


class _InFlight:
    def __enter__(self) -> "_InFlight":
        global _in_flight
        with _in_flight_lock:
            _in_flight += 1
        return self

    def __exit__(self, *_exc: object) -> None:
        global _in_flight
        with _in_flight_lock:
            _in_flight -= 1


def in_flight() -> int:
    with _in_flight_lock:
        return _in_flight


class _Heartbeat:


    def __init__(self, run_id: str, worker_id: str) -> None:
        self.run_id = run_id
        self.worker_id = worker_id
        self.lost = threading.Event()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "_Heartbeat":
        interval = get_settings().worker_heartbeat_seconds
        def _beat() -> None:
            while not self._done.wait(interval):
                try:
                    with SessionLocal() as db:
                        if not work_queue.heartbeat(db, self.run_id, self.worker_id):
                            self.lost.set()
                            return
                except Exception:
                    # A blip must not end the lease early — the next tick
                    # retries, and the lease is many ticks long.
                    logger.warning("worker.heartbeat_failed run_id=%s", self.run_id, exc_info=True)
        self._thread = threading.Thread(target=_beat, name=f"hb-{self.run_id[:8]}", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._done.set()


def _run_once(worker_id: str, slot: int, kinds: list[str]) -> bool:

    with SessionLocal() as db:
        run = work_queue.claim(db, worker_id, kinds)
        if run is None:
            return False
        run_id, kind = run.id, run.kind

    # DETACHED, AND THE SESSION IS CLOSED BEFORE THE WORK STARTS. A tailoring
    # run takes minutes; a session held across it is a pooled connection whose
    # lifetime belongs to a provider's latency — a PostgreSQL backend held for
    # minutes by a process waiting on somebody else's API. The handlers open
    # their own short sessions for the two things they need.
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        if run is None:
            return True
        db.expunge(run)

    started = time.perf_counter()
    beat = _Heartbeat(run_id, worker_id)
    try:
        with beat, _InFlight():
            run_dispatch.execute(run)
    except run_dispatch.UnknownRunKind:
        # Retrying cannot help: no version of this process knows the kind.
        logger.error("worker.unknown_kind run_id=%s kind=%s", run_id, kind)
        _fail(run_id, worker_id, f"No handler for run kind {kind!r}.")
        return True
    except Exception as exc:  # noqa: BLE001 — recorded and retried, never raised
        logger.exception("worker.run_failed run_id=%s kind=%s slot=%s", run_id, kind, slot)
        from app.services.errors import (
            classify,
            reset_after_seconds,
        )

        error_class = classify(exc)
        reset_after = reset_after_seconds(exc)
        defer_until = (
            datetime.now(timezone.utc) + timedelta(seconds=reset_after)
            if reset_after is not None
            else None
        )
        with SessionLocal() as release_db:
            work_queue.release(
                release_db,
                run_id,
                worker_id,
                f"{type(exc).__name__}: {exc}",
                error_class=error_class,
                defer_until=defer_until,
            )
        return True

    if beat.lost.is_set():
        # The reaper decided this worker was dead and the run belongs to
        # somebody else now. Touching it would overwrite whatever they did.
        logger.error(
            "worker.finished_without_lease run_id=%s kind=%s — result may be a duplicate",
            run_id, kind,
        )
        return True

    with SessionLocal() as db:
        work_queue.finish(db, run_id, worker_id)
    # The run body returned, so whatever it checkpointed on the way is spent.
    # A RELEASE deliberately does not do this — resuming is the point.
    run_checkpoint.clear(run_id)
    # The worker's durability boundary for model accounting, the counterpart to
    # the HTTP middleware's. A run is where a build's provider spend is known
    # and where this thread stops working for that user.
    usage.flush()
    logger.info(
        "worker.run_done run_id=%s kind=%s slot=%s ms=%.0f",
        run_id, kind, slot, (time.perf_counter() - started) * 1000,
    )
    return True


def _fail(run_id: str, worker_id: str, message: str) -> None:

    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        if run is None or run.claimed_by != worker_id:
            return
        run.status = "failed"
        run.error = message
        run.claimed_by = None
        run.lease_until = None
        db.commit()
    run_checkpoint.clear(run_id)


def _slot_loop(worker_id: str, slot: int, kinds: list[str]) -> None:

    settings = get_settings()
    if settings.lite_mode:
        _lite_slot_loop(worker_id, slot, kinds)
        return
    while not _stopping.is_set():
        try:
            if not _run_once(worker_id, slot, kinds):
                # SLOWER OVERNIGHT. An empty claim is a real statement against a
                # database billed for being awake, and at the normal poll each
                # slot issues tens of thousands of them a day for a queue with
                # nothing in it. Read per iteration rather than hoisted, so the
                # window takes effect without a restart — and so crossing out of
                # it speeds the loop back up on the next tick.
                _stopping.wait(
                    settings.worker_idle_poll_seconds
                    if quiet_hours.is_quiet()
                    else settings.worker_poll_seconds
                )
        except Exception:
            # The loop itself must survive anything the claim can throw — a
            # dropped database connection is routine and must not silently retire
            # a slot for the life of the process.
            logger.exception("worker.slot_error slot=%s", slot)
            _stopping.wait(settings.worker_poll_seconds)
    logger.info("worker.slot_stopped slot=%s", slot)


def _lite_slot_loop(worker_id: str, slot: int, kinds: list[str]) -> None:
    """The lite slot: claim, and when empty, sleep until a wake (see wake.py).

    The generation is read BEFORE the claim, so a run enqueued after an empty
    claim but before the wait has already advanced it and the wait returns at
    once — no lost wake-ups.
    """

    from app.services.runs import wake

    settings = get_settings()
    while not _stopping.is_set():
        seen = wake.generation()
        try:
            if _run_once(worker_id, slot, kinds):
                continue
        except Exception:
            logger.exception("worker.slot_error slot=%s", slot)
            # A failed claim is usually a dropped connection; back off a little
            # rather than spin, but do not sleep the full idle wait on it.
            _stopping.wait(settings.worker_poll_seconds)
            continue
        wake.wait(seen, settings.lite_idle_wait_seconds)
    logger.info("worker.slot_stopped slot=%s", slot)


def _reaper_loop() -> None:

    if get_settings().lite_mode:
        _lite_reaper_loop()
        return
    while not _stopping.is_set():
        try:
            with SessionLocal() as db:
                work_queue.reclaim_expired(db)
                work_queue.reclaim_orphans(db)
            run_checkpoint.sweep_terminal()
            job_intent_cache.sweep_expired()
        except Exception:
            logger.warning("worker.reaper_failed", exc_info=True)
        _stopping.wait(get_settings().worker_lease_seconds / 3)


def _lite_reaper_loop() -> None:
    """Reap only while this process has runs in flight.

    In the single lite process, an expired lease means this process lost a
    heartbeat mid-run (or died, which the startup reap in
    `reap_stale_agent_runs` covers). With nothing in flight there is nothing
    to reclaim, and a timed reap would be the only thing keeping Neon awake.
    """

    from app.services.runs import wake

    settings = get_settings()
    while not _stopping.is_set():
        if in_flight() == 0:
            wake.wait(wake.generation(), settings.lite_idle_wait_seconds)
            continue
        try:
            with SessionLocal() as db:
                work_queue.reclaim_expired(db)
                work_queue.reclaim_orphans(db)
            run_checkpoint.sweep_terminal()
            job_intent_cache.sweep_expired()
        except Exception:
            logger.warning("worker.reaper_failed", exc_info=True)
        _stopping.wait(settings.worker_lease_seconds / 3)


def served_kinds() -> tuple[list[str], list[str]]:
    """The lanes this process serves, and the kinds they expand to.

    WHY A PROCESS SERVES A SUBSET AT ALL. Every slot claiming every kind means
    four multi-minute tailoring runs can hold the whole worker tier while a
    user-triggered match rebuild waits behind them. Priority
    does not save that case: priority decides who is claimed NEXT, and the next
    claim is minutes away when every slot is inside a resume.

    An unset `WORKER_LANES` serves all of them, which is the single-unit
    deployment and what the tests run. An unknown lane name is refused rather
    than ignored: a typo in a unit file would otherwise produce a worker that
    silently serves nothing, which looks exactly like a queue that is not
    moving.
    """

    raw = (get_settings().worker_lanes or "").strip()
    if not raw:
        return list(run_lanes.ALL_LANES), list(run_dispatch.ALL_KINDS)

    lanes = [part.strip().lower() for part in raw.split(",") if part.strip()]
    unknown = [lane for lane in lanes if lane not in run_lanes.LANE_KINDS]
    if unknown:
        raise SystemExit(
            f"WORKER_LANES names {unknown}, which are not lanes. "
            f"Valid lanes: {', '.join(run_lanes.ALL_LANES)}."
        )

    kinds = [kind for kind in run_lanes.kinds_for_lanes(lanes) if kind in run_dispatch.HANDLERS]
    if not kinds:
        raise SystemExit(f"WORKER_LANES={raw!r} expands to no runnable kind.")
    return lanes, kinds



_inprocess_threads: list[threading.Thread] = []


def start_inprocess() -> None:
    """Run the queue worker inside the API process (LITE_MODE).

    No signal handlers here — uvicorn owns SIGTERM and calls `stop_inprocess`
    from the app's lifespan shutdown. Housekeeping (scheduler, startup reap) is
    started by app.main, not here.
    """

    from app.db import engine
    from app.services.runs import wake

    if _inprocess_threads:
        return
    settings = get_settings()
    wake.install(engine)
    worker_id = work_queue.worker_identity()
    concurrency = max(1, settings.worker_concurrency)
    lanes, kinds = served_kinds()
    _stopping.clear()
    _inprocess_threads.extend(
        threading.Thread(target=_slot_loop, args=(worker_id, slot, kinds), name=f"slot-{slot}", daemon=True)
        for slot in range(concurrency)
    )
    _inprocess_threads.append(threading.Thread(target=_reaper_loop, name="reaper", daemon=True))
    for thread in _inprocess_threads:
        thread.start()
    logger.info(
        "worker.inprocess_started id=%s concurrency=%s lanes=%s idle_wait=%ss",
        worker_id, concurrency, ",".join(lanes), settings.lite_idle_wait_seconds,
    )


def stop_inprocess(timeout: float = 25.0) -> None:
    """Stop claiming, let in-flight runs finish for up to `timeout` seconds.

    Anything still running past that is recovered by the lease: the next boot's
    `reap_stale_agent_runs` requeues it once its lease has expired.
    """

    from app.services.runs import wake

    if not _inprocess_threads:
        return
    _stopping.set()
    wake.notify()
    deadline = time.monotonic() + timeout
    for thread in _inprocess_threads:
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
    alive = [t.name for t in _inprocess_threads if t.is_alive()]
    logger.info("worker.inprocess_stopped still_running=%s", alive)
    _inprocess_threads.clear()


def main() -> int:
    settings = get_settings()
    if not may_run_queued_work():
        logger.error("worker.wrong_role app_role=%s — set APP_ROLE=worker", settings.app_role)
        return 2

    worker_id = work_queue.worker_identity()
    concurrency = max(1, settings.worker_concurrency)
    lanes, kinds = served_kinds()

    #: Set on the SECOND signal: the first asks the fleet to drain, the second
    #: means "now, even if runs are still in flight".
    _force_stop = threading.Event()

    def _on_signal(signum: int, _frame: object) -> None:
        if _stopping.is_set():
            logger.warning("worker.signal signum=%s forcing", signum)
            _force_stop.set()
        else:
            logger.info("worker.signal signum=%s draining", signum)
            _stopping.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    logger.info(
        "worker.started id=%s concurrency=%s lanes=%s kinds=%s lease=%ss",
        worker_id, concurrency, ",".join(lanes), ",".join(kinds), settings.worker_lease_seconds,
    )

    # The warm loops live here now, not on the web tier: they keep the HNSW
    # pages and the provider TLS pool hot for retrieval and reranking, and
    # after the split those happen only on this machine.
    #
    # ONE PROCESS, not one per lane unit — see `worker_housekeeping`.
    if settings.worker_housekeeping:
        from app.main import start_housekeeping

        start_housekeeping()
        logger.info("worker.housekeeping_owner id=%s", worker_id)
    else:
        logger.info("worker.housekeeping_skipped id=%s lanes=%s", worker_id, ",".join(lanes))

    threads = [
        threading.Thread(target=_slot_loop, args=(worker_id, slot, kinds), name=f"slot-{slot}", daemon=True)
        for slot in range(concurrency)
    ]
    threads.append(threading.Thread(target=_reaper_loop, name="reaper", daemon=True))
    for thread in threads:
        thread.start()

    # DRAIN, DON'T SEVER. A run takes minutes; killing its thread mid-run costs
    # the user one of their three attempts and a whole requeue. On the first
    # signal the slots stop CLAIMING but finish the run they hold, and the main
    # thread waits for them with no timeout — a deploy therefore drains instead
    # of dropping in-flight work. The second signal forces an immediate exit,
    # which is the operator's escape hatch and matches systemd's SIGKILL after
    # `TimeoutStopSec` (set generously on the generation units).
    while any(thread.is_alive() for thread in threads):
        if _force_stop.is_set():
            logger.warning("worker.forced_stop id=%s", worker_id)
            break
        time.sleep(0.5)
    if _force_stop.is_set():
        # In-flight runs are reclaimed by the reaper in another worker process
        # once their (now unrefreshed) leases expire — a forced stop is exactly
        # the crash the lease mechanism exists to survive, and deferring here
        # would mean touching rows while their threads are dying under us.
        logger.warning("worker.forced_stop id=%s", worker_id)
        return 0
    for thread in threads:
        thread.join(timeout=30)
    logger.info("worker.stopped id=%s", worker_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
