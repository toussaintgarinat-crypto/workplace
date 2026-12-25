"""S287 — lance `test_dashboard_fils.js` (le front n'a pas d'autre banc d'exécution)."""
import os
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_un_fil_quitte_ne_touche_plus_l_ecran():
    r = subprocess.run(["node", os.path.join(os.path.dirname(__file__), "test_dashboard_fils.js")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
