import json
import re
from pathlib import Path

import main

M = json.loads((Path(__file__).parent / "manifest.json").read_text())
CAPS = {c["nom"]: c for c in M["capacites"]}


def test_identite_et_port():
    assert M["nom"] == "support" and M["port"] == 6250
    assert M["url_sante"] == "http://host.docker.internal:6250/sante"


LECTURE = {"support_tickets", "support_diagnostic", "support_synchroniser", "support_triage"}
SOUMISES = {"support_repondre", "support_clore", "support_rouvrir"}


def test_capacites_lecture_et_soumises_a_approbation():
    assert set(CAPS) == LECTURE | SOUMISES
    for n in LECTURE:
        assert CAPS[n]["action"] is False and "sensibilite" not in CAPS[n], n
    for n in SOUMISES:  # tout ce qui écrit vers l'extérieur ou change un statut passe par l'humain
        assert CAPS[n]["action"] is True and CAPS[n]["sensibilite"] == "reversible", n
    assert CAPS["support_diagnostic"]["chemin"] == "/tickets/{ticket_id}/diagnostic"
    assert "prerequis" not in json.dumps(M)


def test_chaque_capacite_correspond_a_une_route_reelle():
    routes = {(m, r.path): r for r in main.app.routes for m in getattr(r, "methods", ())}
    for c in CAPS.values():
        assert (c["methode"], c["chemin"]) in routes, c["nom"]


def test_parametres_declares_egaux_aux_parametres_de_la_route():
    routes = {(m, r.path): r for r in main.app.routes for m in getattr(r, "methods", ())}
    for c in CAPS.values():
        dep = routes[(c["methode"], c["chemin"])].dependant
        reels = {p.alias for p in dep.path_params + dep.query_params}
        assert reels <= set(c["params"]), c["nom"]  # + paramètres du corps JSON (POST)
        if c["methode"] == "GET":
            assert set(c["params"]) == reels, c["nom"]
        for p in re.findall(r"{(\w+)}", c["chemin"]):
            assert c["params"][p].get("requis") is True


def test_descriptions_annoncent_le_balisage():
    d = {n: c["description"] for n, c in CAPS.items()}
    assert "donnee_externe" in d["support_diagnostic"] and "jamais" in d["support_diagnostic"].lower()
    for mot in ("non_configure", "indisponible", "absent", "livraison_etat", "livraison_logs"):
        assert mot in d["support_diagnostic"]
    assert "donnee_externe" in d["support_tickets"] and "utilisateurs" in d["support_tickets"]
