"""Standalone job worker: `python -m app.worker`. Run it as its own service (on AWS: an ECS service) and set
JOB_WORKER_IN_APP=false on the API, or run both; jobs are claimed safely by any number of workers."""
import logging
import signal
import threading

import app.models  # noqa: F401  (register every table)
from app.services import course_builder, ingest  # noqa: F401  (register job handlers)
from app.services.jobs import worker_loop


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    worker_loop(stop)


if __name__ == "__main__":
    main()
