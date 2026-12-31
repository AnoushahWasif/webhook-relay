"""The real Redis and Celery ends. The whole path runs in the quickstart job in CI."""

import json
import os
import socket
from collections.abc import Iterator
from uuid import uuid4

import pytest
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import ConnectionError as RedisGone

from relay.deliveries import Job
from relay.queue import QUEUE, TASK, Queue, QueueDown, make_celery
from relay.settings import Settings


def settings(redis_url: str, **extra: object) -> Settings:
    return Settings(_env_file=None, database_url="postgresql://x/y", redis_url=redis_url, **extra)  # type: ignore[arg-type]


@pytest.fixture
def redis_url() -> Iterator[str]:
    url = os.environ.get("RELAY_TEST_REDIS_URL")
    if not url:
        if os.environ.get("CI"):
            pytest.fail("RELAY_TEST_REDIS_URL must be set in CI")
        pytest.skip("needs RELAY_TEST_REDIS_URL")
    with Redis.from_url(url) as redis:
        redis.delete(QUEUE)
        yield url
        redis.delete(QUEUE)


def test_a_job_reaches_redis_and_takes_up_room(redis_url: str) -> None:
    queue, job = Queue(settings(redis_url, queue_limit=2)), Job(uuid4(), uuid4())
    assert queue.room() == 2
    queue.publish(job)
    assert queue.room() == 1
    with Redis.from_url(redis_url) as redis:
        message = json.loads(redis.lindex(QUEUE, 0) or "")
    assert message["headers"]["task"] == TASK
    assert str(job.claim) in message["headers"]["argsrepr"]
    queue.publish(job)
    queue.publish(job)
    assert queue.room() == 0
    queue.close()


def test_redis_being_down_is_one_kind_of_error() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        queue = Queue(settings(f"redis://127.0.0.1:{taken.getsockname()[1]}/0"))
        with pytest.raises(QueueDown):
            queue.room()
        with pytest.raises(QueueDown):
            queue.publish(Job(uuid4(), uuid4()))
        queue.close()


def test_a_lease_shorter_than_a_try_is_refused() -> None:
    with pytest.raises(ValidationError, match="send_lease"):
        settings("redis://x", send_timeout=40, send_lease=60)


def test_the_default_schedule_is_ten_tries_over_about_three_days() -> None:
    made = settings("redis://x")
    assert made.max_attempts == 10
    assert 3 < sum(made.retry_delays) / 86_400 < 3.5


def test_a_slot_comes_back_when_redis_goes_away_during_the_ack(
    redis_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = Queue(settings(redis_url))
    queue.publish(Job(uuid4(), uuid4()))
    with make_celery(settings(redis_url)).connection_for_read() as connection:
        channel = connection.channel()
        channel.basic_qos(0, 1, False)
        message = channel.basic_get(QUEUE)
        assert not channel.qos.can_consume()

        def gone(*args: object, **kwargs: object) -> None:
            raise RedisGone

        with monkeypatch.context() as broken:
            broken.setattr(channel.qos, "_remove_from_indices", gone)
            with pytest.raises(RedisGone):
                channel.basic_ack(message.delivery_tag)
        assert channel.qos.can_consume()
        channel.qos.restore_at_shutdown = False
    queue.close()
