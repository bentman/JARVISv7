from __future__ import annotations

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from backend.app.core.settings import Settings

CONNECT_TIMEOUT_SECONDS = 0.5


def new_client(settings: Settings, *, socket_timeout: float) -> redis.Redis:
    # The library retries with growing pauses by default, which holds a reply for about 25 seconds
    # when Redis is off.
    return redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        max_connections=settings.redis_max_connections,
        socket_timeout=socket_timeout,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        retry=Retry(NoBackoff(), 0),
        decode_responses=True,
    )

