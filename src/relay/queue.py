"""Redis and Celery. They only carry work: PostgreSQL knows what is left to do."""

from celery import Celery
from kombu.exceptions import OperationalError
from kombu.transport import redis as kombu_redis
from kombu.transport import virtual
from redis import Redis
from redis.exceptions import RedisError

from relay.deliveries import Job
from relay.settings import Settings

QUEUE = "deliveries"
TASK = "relay.deliver"


class QueueDown(Exception):
    pass


class SlotsComeBack(kombu_redis.QoS):
    """Kombu gives a job's slot back only after Redis has confirmed the ack. If Redis goes away
    while every slot is taken, none comes back. The worker then never asks for another job, so it
    never sees that the connection is dead, and sits there until someone restarts it."""

    def ack(self, delivery_tag: str) -> None:
        try:
            super().ack(delivery_tag)  # type: ignore[no-untyped-call]
        except (RedisError, OSError):
            # Losing the ack is fine: a job that comes back holds an old claim and is dropped.
            virtual.QoS.ack(self, delivery_tag)  # type: ignore[no-untyped-call]
            raise


def make_celery(settings: Settings) -> Celery:
    kombu_redis.Channel.QoS = SlotsComeBack
    app = Celery("relay", broker=settings.redis_url.get_secret_value())
    app.conf.update(
        task_default_queue=QUEUE,
        task_ignore_result=True,
        task_serializer="json",
        accept_content=["json"],
        # Celery's own retries and late acks aren't used: a job that vanishes is due again once
        # its lease is over, whatever made it vanish.
        worker_prefetch_multiplier=1,
        # Ends a worker stuck where the send timeout can't reach, such as a name lookup.
        task_time_limit=settings.send_lease,
        # Otherwise anyone who reaches Redis can shut the workers down.
        worker_enable_remote_control=False,
        broker_connection_retry_on_startup=True,
        broker_transport_options={"socket_connect_timeout": 5, "socket_timeout": 10},
    )
    return app


class Queue:
    def __init__(self, settings: Settings) -> None:
        self._limit = settings.queue_limit
        self._celery = make_celery(settings)
        self._redis = Redis.from_url(
            settings.redis_url.get_secret_value(), socket_connect_timeout=5, socket_timeout=5
        )

    def room(self) -> int:
        """How many more jobs fit. Queuing more than workers can do soon only makes jobs that
        run out of time while they wait."""
        try:
            return max(0, self._limit - int(self._redis.llen(QUEUE)))
        except RedisError as error:
            raise QueueDown from error

    def publish(self, job: Job) -> None:
        try:
            self._celery.send_task(
                TASK, args=[str(job.delivery_id), str(job.claim)], queue=QUEUE, retry=False
            )
        except (OperationalError, RedisError, OSError) as error:
            raise QueueDown from error

    def close(self) -> None:
        self._redis.close()
        self._celery.close()
