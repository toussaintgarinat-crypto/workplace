"""Config de test : DB + archive temporaires AVANT tout import ; mode dry_run, pas de réseau."""
import os
import tempfile
import uuid

_d = os.path.join(tempfile.gettempdir(), "courrier_test_" + uuid.uuid4().hex[:8])
os.makedirs(_d)
os.environ["COURRIER_DB"] = os.path.join(_d, "courrier.db")
os.environ["COURRIER_ARCHIVE_DIR"] = os.path.join(_d, "archive")
for k in ("COURRIER_API_KEYS", "LAPOSTE_API_KEY", "MEMOIRE_KEY"):
    os.environ.pop(k, None)
os.environ["COURRIER_MODE"] = "dry_run"
os.environ["COURRIER_WEBHOOK_SECRET"] = "secret-test"
os.environ["MEMOIRE_URL"] = "http://127.0.0.1:9"   # injoignable : prouve le best-effort
