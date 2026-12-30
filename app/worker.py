"""
The batch worker: `python -m app.worker`. Pulls documents off the Redis queue and
runs them through the pipeline. Run as many as you have cores to spare - each
document already fans its field reads across FIELD_OCR_WORKERS threads, so a couple
of workers saturate a typical machine.

    python -m app.worker            # run until stopped
    python -m app.worker --burst    # drain the queue, then exit
    python -m app.worker --healthcheck  # exit 0 if a worker in THIS container is registered and heartbeating (Docker health check)

RQ's default worker forks a child per job, which Windows cannot do, so there it
falls back to SimpleWorker (runs each job in the worker process itself). A job
that hangs is then only cut off by a timer thread, so prefer the default worker
(Linux, the Docker image) where it matters.

The scheduler is on because retry intervals are implemented by it: without it a
retried job with a delay would never be requeued.

Each job resets the PaddleOCR read counters and logs them when it ends (counts only), because a
forked child's in-process counters would otherwise be lost with it.
"""

import argparse
import os
import socket
import sys
from datetime import datetime, timedelta, timezone

from rq import SimpleWorker, Worker
from rq.executions import Execution
from rq.job import Job
from rq.queue import Queue
from rq.worker import BaseWorker

from app.job_queue import get_queue
from app.modules import paddle_ocr
from app.runtime import configure_logging, configure_tesseract


class _PaddleCountsPerJob(BaseWorker):
    """Per-job PaddleOCR counters. perform_job runs in the forked child (Worker) or in-process (SimpleWorker), so
    resetting first makes the line one job's reads either way. A mixin on BaseWorker: Worker and SimpleWorker are
    siblings in RQ 3, and each must keep its own execute_job (fork or not)."""

    def perform_job(self, job: Job, queue: Queue, execution: Execution) -> bool:
        paddle_ocr.reset_counters()
        try:
            return super().perform_job(job, queue, execution)
        finally:
            paddle_ocr.log_summary(f"job {job.id}")


class PaddleCountsWorker(_PaddleCountsPerJob, Worker):
    pass


class PaddleCountsSimpleWorker(_PaddleCountsPerJob, SimpleWorker):
    pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--burst", action="store_true", help="exit once the queue is empty")
    parser.add_argument("--healthcheck", action="store_true", help="exit 0 if a worker on this host is alive, else 1")
    args = parser.parse_args()
    if args.healthcheck:
        sys.exit(0 if _alive_here() else 1)

    configure_tesseract()
    configure_logging()

    queue = get_queue()
    worker_class = PaddleCountsWorker if hasattr(os, "fork") else PaddleCountsSimpleWorker
    worker_class([queue], connection=queue.connection).work(burst=args.burst, with_scheduler=True)


def _alive_here() -> bool:
    """A worker registered from this host (a container's hostname is its own) whose last heartbeat is recent. RQ sends one at
    least every worker_ttl seconds (420 by default), also while a long job runs, so twice that is dead, not busy."""
    queue = get_queue()
    now = datetime.now(timezone.utc)
    for worker in Worker.all(connection=queue.connection):
        beat = worker.last_heartbeat
        if worker.hostname == socket.gethostname() and beat is not None:
            beat = beat if beat.tzinfo else beat.replace(tzinfo=timezone.utc)
            if now - beat < timedelta(seconds=2 * worker.worker_ttl):
                return True
    return False


if __name__ == "__main__":
    main()
