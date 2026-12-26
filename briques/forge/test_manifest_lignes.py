"""Essai réel : sans description des lignes, le modèle envoyait une liste vide."""
import json
from pathlib import Path


def test_les_lignes_d_un_devis_sont_decrites():
    caps = json.loads((Path(__file__).parent / "manifest.json").read_text())["capacites"]
    lignes = [c["params"]["lignes"] for c in caps if "lignes" in c.get("params", {})]
    assert lignes
    for p in lignes:
        assert {"description", "prix_unitaire"} <= set(p["items"]["required"])
