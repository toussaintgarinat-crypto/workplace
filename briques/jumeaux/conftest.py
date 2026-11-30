"""Config de test : données temporaires AVANT tout import des modules de la brique."""
import os
import tempfile

os.environ["JUMEAUX_DATA"] = tempfile.mkdtemp(prefix="jumeaux_test_")
os.environ.pop("API_KEYS", None)   # clés libres en test (isolation par empreinte)
