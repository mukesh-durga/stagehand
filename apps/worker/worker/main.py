"""Worker entrypoint: `python -m worker.main`."""

import logging

from worker.consumer import Worker
from worker.metrics import start_metrics_server
from worker.security.redaction import install_log_scrubbing


def main() -> None:
    install_log_scrubbing()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logger = logging.getLogger(__name__)
    worker = Worker()
    worker.install_signal_handlers()
    start_metrics_server(worker.settings.worker_metrics_port)
    logger.info(
        "Stagehand worker %s started; consuming stream %s (group %s)",
        worker.worker_id,
        worker.queue.stream,
        worker.queue.group,
    )
    worker.run()
    logger.info("Stagehand worker %s stopped; stats=%s", worker.worker_id, dict(worker.stats))


if __name__ == "__main__":
    main()
