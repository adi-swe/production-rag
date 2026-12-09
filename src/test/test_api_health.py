from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from src.main import app


@pytest.mark.parametrize("available, expected_status", [(True, 200), (False, 503)])
def test_health_checks_database_and_reports_readiness(available, expected_status):
    session = Mock()
    if not available:
        session.execute.side_effect = OperationalError(None, None, Exception("private details"))

    @contextmanager
    def get_session():
        yield session

    database = Mock(get_session=get_session)
    with patch("src.main.make_database", return_value=database), TestClient(app) as client:
        response = client.get("/api/v1/health")

    assert response.status_code == expected_status
    assert response.json()["status"] == ("ok" if available else "degraded")
    assert response.json()["services"]["database"] == ("healthy" if available else "unhealthy")
    assert "private details" not in response.text
    assert str(session.execute.call_args.args[0]) == "SELECT 1"
    database.teardown.assert_called_once()
