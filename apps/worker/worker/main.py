"""Worker entrypoint: `python -m worker.main`."""

import logging

from worker.ai.model_router import get_provider
from worker.config import get_settings
from worker.consumer import Worker
from worker.integrations.loader import load_integrations
from worker.metrics import start_metrics_server
from worker.security.redaction import install_log_scrubbing


def main() -> None:
    install_log_scrubbing()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logger = logging.getLogger(__name__)
    # Plugins and connections are validated before consuming anything: a bad
    # integrations file or an unknown MODEL_PROVIDER stops the worker here.
    settings = get_settings()
    from worker import production_guard
    from worker.config import check_free_tier_safety

    production_guard.enforce(settings)  # refuses unsafe production settings

    for warning in check_free_tier_safety(settings):  # raises for paid platform inference
        logger.warning("configuration: %s", warning)
    load_integrations(settings)
    get_provider(settings)
    worker = Worker()
    worker.install_signal_handlers()
    start_metrics_server(worker.settings.worker_metrics_port)
    # Credential tests and model discovery for personal provider keys (BYOK).
    from worker.provider_tasks import ProviderTaskLoop

    ProviderTaskLoop(worker.redis, worker.stop_event).start()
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
