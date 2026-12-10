"""Config de test : DB temporaire AVANT tout import ; aucun réseau, aucune clé."""
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(__file__))
_d = os.path.join(tempfile.gettempdir(), "prospects_test_" + uuid.uuid4().hex[:8])
os.makedirs(_d)
os.environ["PROSPECTS_DB"] = os.path.join(_d, "prospects.db")
for k in ("PROSPECTS_API_KEYS", "PROSPECTS_LLM_MODEL", "GATEWAY_URL", "GATEWAY_KEY", "YOP_URL", "YOP_TOKEN"):
    os.environ.pop(k, None)
