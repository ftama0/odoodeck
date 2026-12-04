import threading
import time

from odoodeck import state
from odoodeck.events import EventBus
from odoodeck.jobs import JobManager, JobState


def wait_for(manager, job_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = manager.get(job_id)
        if job.state in (JobState.DONE, JobState.FAILED, JobState.CANCELLED):
            return job
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def test_job_reports_progress_and_finishes(tmp_path):
    conn = state.connect(tmp_path / "s.db")
    manager = JobManager(EventBus(), conn)

    def work(ctx):
        ctx.progress(0.5, "halfway")

    job = wait_for(manager, manager.submit("demo", work).id)
    assert job.state == JobState.DONE
    assert job.progress == 1.0
    row = conn.execute("SELECT state, message FROM jobs WHERE id = ?", (job.id,)).fetchone()
    assert (row["state"], row["message"]) == ("done", "halfway")


def test_failing_job_keeps_the_error():
    manager = JobManager(EventBus())

    def boom(ctx):
        raise ValueError("bad dump")

    job = wait_for(manager, manager.submit("restore", boom).id)
    assert job.state == JobState.FAILED
    assert job.error == "ValueError: bad dump"


def test_cancel_stops_at_next_check():
    manager = JobManager(EventBus())
    started = threading.Event()

    def slow(ctx):
        started.set()
        while True:
            ctx.check_cancelled()
            time.sleep(0.01)

    job = manager.submit("slow", slow)
    started.wait(2)
    assert manager.cancel(job.id)
    assert wait_for(manager, job.id).state == JobState.CANCELLED
    assert not manager.cancel(job.id)
