import argparse
import asyncio
import socket
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.database import close_database, get_database_engine, get_session_factory
from app.core.logging import get_logger
from app.core.redis import close_redis, get_redis_client
from app.core.request_events import (
    REQUEST_EVENT_CONSUMER_GROUP,
    REQUEST_EVENT_DEAD_LETTER_STREAM,
    REQUEST_EVENT_RETRY_PREFIX,
    REQUEST_EVENT_STREAM,
    RequestEvent,
    ensure_request_event_consumer_group,
    insert_request_event_batch,
)


logger = get_logger(__name__)
STREAM_EVENT_FIELDS = frozenset(
    {
        "event_id",
        "request_id",
        "timestamp",
        "tenant_id",
        "service_id",
        "endpoint",
        "method",
        "status_code",
        "latency_ms",
        "upstream_latency_ms",
        "cache_hit",
        "rate_limited",
        "instance_id",
        "retry_count",
        "error_category",
    }
)


class RequestEventWorker:
    def __init__(
        self,
        redis: Redis,
        session_factory: async_sessionmaker[AsyncSession],
        consumer_name: str,
        settings: Settings,
    ) -> None:
        self.redis = redis
        self.session_factory = session_factory
        self.consumer_name = consumer_name
        self.settings = settings
        self._claim_cursor = "0-0"

    async def run_once(self) -> int:
        await ensure_request_event_consumer_group(self.redis)
        reclaimed = await self.redis.xautoclaim(
            REQUEST_EVENT_STREAM,
            REQUEST_EVENT_CONSUMER_GROUP,
            self.consumer_name,
            min_idle_time=self.settings.request_event_claim_idle_ms,
            start_id=self._claim_cursor,
            count=self.settings.request_event_batch_size,
        )
        self._claim_cursor = reclaimed[0]
        entries = reclaimed[1]
        if entries:
            await self.process_entries(entries)
            return len(entries)

        messages = await self.redis.xreadgroup(
            REQUEST_EVENT_CONSUMER_GROUP,
            self.consumer_name,
            {REQUEST_EVENT_STREAM: ">"},
            count=self.settings.request_event_batch_size,
            block=self.settings.request_event_block_ms,
        )
        if not messages:
            return 0
        entries = messages[0][1]
        await self.process_entries(entries)
        return len(entries)

    async def process_entries(self, entries: list[tuple[str, dict[str, Any]]]) -> None:
        parsed: list[tuple[str, RequestEvent, dict[str, Any]]] = []
        for message_id, fields in entries:
            try:
                parsed.append(
                    (message_id, RequestEvent.from_stream_fields(fields), fields)
                )
            except (KeyError, TypeError, ValueError):
                await self._record_failure(message_id, fields, "invalid_event")

        if not parsed:
            return

        try:
            async with self.session_factory() as session:
                async with session.begin():
                    await insert_request_event_batch(
                        session,
                        [event for _, event, _ in parsed],
                    )
        except Exception:
            logger.exception(
                "Request event batch insert failed",
                extra={
                    "consumer_name": self.consumer_name,
                    "batch_size": len(parsed),
                    "error_category": "database_insert_failed",
                },
            )
            for message_id, _, fields in parsed:
                await self._record_failure(
                    message_id,
                    fields,
                    "database_insert_failed",
                )
            return

        message_ids = [message_id for message_id, _, _ in parsed]
        await self.redis.xack(
            REQUEST_EVENT_STREAM,
            REQUEST_EVENT_CONSUMER_GROUP,
            *message_ids,
        )
        retry_keys = [self._retry_key(message_id) for message_id in message_ids]
        await self.redis.delete(*retry_keys)

    async def _record_failure(
        self,
        message_id: str,
        fields: dict[str, Any],
        category: str,
    ) -> None:
        retry_key = self._retry_key(message_id)
        attempts = int(await self.redis.incr(retry_key))
        if attempts == 1:
            await self.redis.expire(retry_key, 604_800)
        if attempts < self.settings.request_event_max_attempts:
            logger.warning(
                "Request event will be retried",
                extra={
                    "message_id": message_id,
                    "delivery_attempts": attempts,
                    "error_category": category,
                },
            )
            return

        dead_letter = {
            name: str(value)
            for name, value in fields.items()
            if name in STREAM_EVENT_FIELDS
        }
        dead_letter.update(
            {
                "source_message_id": message_id,
                "failure_category": category,
                "delivery_attempts": str(attempts),
                "dead_lettered_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        await self.redis.xadd(
            REQUEST_EVENT_DEAD_LETTER_STREAM,
            dead_letter,
            maxlen=self.settings.request_event_dead_letter_maxlen,
            approximate=True,
        )
        await self.redis.xack(
            REQUEST_EVENT_STREAM,
            REQUEST_EVENT_CONSUMER_GROUP,
            message_id,
        )
        await self.redis.delete(retry_key)
        logger.error(
            "Request event moved to dead-letter stream",
            extra={
                "message_id": message_id,
                "delivery_attempts": attempts,
                "error_category": category,
            },
        )

    @staticmethod
    def _retry_key(message_id: str) -> str:
        return f"{REQUEST_EVENT_RETRY_PREFIX}:{message_id}"

    async def run(self) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Request event worker iteration failed",
                    extra={"consumer_name": self.consumer_name},
                )
                await asyncio.sleep(1)


async def run_worker(consumer_name: str) -> None:
    redis = get_redis_client()
    worker = RequestEventWorker(
        redis=redis,
        session_factory=get_session_factory(),
        consumer_name=consumer_name,
        settings=get_settings(),
    )
    try:
        await worker.run()
    finally:
        await close_redis(redis)
        await close_database(get_database_engine())


def main() -> None:
    parser = argparse.ArgumentParser(description="Consume API Sentinel request events")
    parser.add_argument(
        "--consumer-name",
        default=f"{socket.gethostname()}-{uuid4().hex[:8]}",
    )
    args = parser.parse_args()
    try:
        asyncio.run(run_worker(args.consumer_name))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
