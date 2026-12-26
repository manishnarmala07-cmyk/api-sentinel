import asyncio
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import get_settings
from app.core.destination_security import validate_destination
from app.models.entities import HealthStatus, ServiceInstance


class HealthMonitor:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        http_client: httpx.AsyncClient,
        interval_seconds: float,
    ) -> None:
        self.session_factory = session_factory
        self.http_client = http_client
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None

    async def check_once(self) -> None:
        async with self.session_factory() as session:
            result = await session.execute(
                select(ServiceInstance).where(ServiceInstance.is_active.is_(True))
            )
            instances = list(result.scalars().all())

        if not instances:
            return

        semaphore = asyncio.Semaphore(10)

        async def check(instance: ServiceInstance) -> None:
            async with semaphore:
                response_status_code = None
                try:
                    base_url = await validate_destination(instance.base_url)
                    health_path = instance.health_check_path or "/health"
                    if not health_path.startswith("/"):
                        health_path = f"/{health_path}"
                    started = time.monotonic()
                    response = await self.http_client.get(
                        f"{base_url}{health_path}",
                        headers={"User-Agent": "API-Sentinel-HealthCheck"},
                        timeout=get_settings().gateway_health_timeout_seconds,
                    )
                    response_status_code = response.status_code
                    latency = int((time.monotonic() - started) * 1000)
                    status = HealthStatus.HEALTHY if 200 <= response.status_code < 400 else HealthStatus.UNHEALTHY
                except Exception:
                    latency = None
                    status = HealthStatus.UNHEALTHY

                async with self.session_factory() as session:
                    result = await session.execute(
                        select(ServiceInstance).where(ServiceInstance.id == instance.id)
                    )
                    tracked = result.scalar_one_or_none()
                    if tracked is not None:
                        tracked.health_status = status
                        tracked.last_health_check_at = datetime.now(timezone.utc)
                        tracked.health_check_latency_ms = latency
                        tracked.last_health_status_code = response_status_code
                        await session.commit()

        await asyncio.gather(*(check(instance) for instance in instances))

    async def run(self) -> None:
        while True:
            await self.check_once()
            await asyncio.sleep(self.interval_seconds)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
