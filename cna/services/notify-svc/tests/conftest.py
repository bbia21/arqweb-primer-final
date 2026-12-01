import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.store import Store


@pytest.fixture
def store():
    return Store(fakeredis.FakeAsyncRedis(decode_responses=True))


@pytest.fixture
def client(store):
    with TestClient(create_app(store=store, start_background=False)) as c:
        yield c
