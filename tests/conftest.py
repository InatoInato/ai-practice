import httpx
import pytest
from fastapi.testclient import TestClient

from ai_practice.api.main import app


@pytest.fixture
def mock_api(monkeypatch):
    client_class = httpx.Client

    def install(handler):
        def create_client(**kwargs):
            return client_class(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(httpx, "Client", create_client)

    return install


@pytest.fixture
def client():
    with TestClient(app) as client:
        yield client
