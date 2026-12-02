"""Config de test : DB + archive temporaires AVANT tout import ; mode dry_run, aucun réseau."""
import os
import tempfile
import uuid

_d = os.path.join(tempfile.gettempdir(), "signature_test_" + uuid.uuid4().hex[:8])
os.makedirs(_d)
os.environ["SIGNATURE_DB"] = os.path.join(_d, "signature.db")
os.environ["SIGNATURE_ARCHIVE_DIR"] = os.path.join(_d, "archive")
for k in ("SIGNATURE_API_KEYS", "DOCUMENSO_API_TOKEN", "DOCUMENSO_URL", "MEMOIRE_KEY"):
    os.environ.pop(k, None)
os.environ["SIGNATURE_MODE"] = "dry_run"
os.environ["DOCUMENSO_WEBHOOK_SECRET"] = "secret-test"
os.environ["MEMOIRE_URL"] = "http://127.0.0.1:9"   # injoignable : prouve le best-effort
