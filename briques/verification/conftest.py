"""Config de test : DB temporaire AVANT tout import ; mode dry_run, aucun réseau."""
import os
import tempfile
import uuid

_d = os.path.join(tempfile.gettempdir(), "verification_test_" + uuid.uuid4().hex[:8])
os.makedirs(_d)
os.environ["VERIFICATION_DB"] = os.path.join(_d, "verification.db")
for k in ("VERIFICATION_API_KEYS", "VERIFICATION_PEPPER", "VERIFICATION_DESTINATAIRES_AUTORISES",
          "VERIFICATION_SMTP_USER", "VERIFICATION_SMTP_PASSWORD", "TELEPHONIE_URL", "VERIFICATION_SMS_DE"):
    os.environ.pop(k, None)
os.environ["VERIFICATION_MODE"] = "dry_run"
os.environ["VERIFICATION_DELAI_MIN_S"] = "0"
