from __future__ import annotations

import logging
import time

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from backend.app.core.settings import Settings, load_settings

_LOGGER = logging.getLogger(__name__)
_CLIENT: redis.Redis | None = None
_NEXT_RETRY_AT: float | None = None
_RETRY_COOLDOWN_SECONDS = 30.0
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


def get_client() -> redis.Redis | None:
    global _CLIENT, _NEXT_RETRY_AT
    if _CLIENT is not None:
        return _CLIENT
    now = time.monotonic()
    if _NEXT_RETRY_AT is not None and now < _NEXT_RETRY_AT:
        return None
    settings = load_settings()
    try:
        client = new_client(settings, socket_timeout=settings.redis_socket_timeout)
        client.ping()
        _CLIENT = client
        _NEXT_RETRY_AT = None
    except Exception as exc:
        _LOGGER.warning("Redis unavailable; cache disabled: %s", exc)
        _CLIENT = None
        _NEXT_RETRY_AT = time.monotonic() + _RETRY_COOLDOWN_SECONDS
    return _CLIENT
