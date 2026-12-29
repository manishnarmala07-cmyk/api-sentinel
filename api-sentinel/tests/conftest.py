import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import get_database_session
from app.main import app
from app.models import Base


TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture(scope="session")
def test_engine():
    engine = create_async_engine(TEST_DATABASE_URL, pool_pre_ping=True)

    async def reset_database():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(reset_database())
    yield engine

    async def dispose_database():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    asyncio.run(dispose_database())


@pytest.fixture
def client(test_engine):
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)

    async def override_database_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_database_session] = override_database_session
    with TestClient(app) as test_client:
        previous_event_mode = app.state.request_event_mode
        previous_event_factory = app.state.analytics_session_factory
        app.state.request_event_mode = "direct"
        app.state.analytics_session_factory = session_factory
        try:
            yield test_client
        finally:
            app.state.request_event_mode = previous_event_mode
            app.state.analytics_session_factory = previous_event_factory
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def clean_database(test_engine):
    async def reset_database():
        async with test_engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(reset_database())
