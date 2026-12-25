"""Une base neuve par test."""
import pytest


@pytest.fixture(autouse=True)
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIENTS_DB", str(tmp_path / "clients.db"))
