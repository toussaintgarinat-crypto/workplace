import os
import tempfile

_db = os.path.join(tempfile.gettempdir(), "badgeuse_test.db")
os.environ["BADGEUSE_DB"] = _db
os.environ["BADGEUSE_KEYS"] = "restaurant:cle-a,nami:cle-b"
os.environ["BADGEUSE_SECRET"] = "secret-de-test"

if os.path.exists(_db):
    os.remove(_db)
