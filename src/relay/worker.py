"""The Celery worker: celery -A relay.worker worker"""

from functools import cache
from uuid import UUID

from sqlalchemy import Engine

from relay.db import make_engine
from relay.deliveries import Job
from relay.queue import TASK, make_celery
from relay.settings import Settings
from relay.worker_tasks import deliver

settings = Settings()
app = make_celery(settings)


@cache
def _engine() -> Engine:
    # Made on first use, so each worker process has its own. Connections can't be shared by a fork.
    return make_engine(settings.database_url.get_secret_value())


def _deliver(delivery_id: str, claim: str) -> None:
    deliver(_engine(), Job(UUID(delivery_id), UUID(claim)), settings)


app.task(name=TASK)(_deliver)
