import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ["SUPPORT_API_KEYS"] = ""      # les tests posent leurs propres clés
os.environ["GLITCHTIP_URL"] = "http://glitchtip.test"
os.environ["GLITCHTIP_TOKEN"] = "jeton-de-test"
os.environ["SUPPORT_APPS"] = "calendrier-familial"

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _donnees_isolees(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_DATA", str(tmp_path / "data"))
