"""S265 — l'assistant gère Forge de A à Z : routes de gestion + garde-fous comptables."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main

MANIFEST = json.loads((Path(__file__).parent / "manifest.json").read_text())
CAPS = {c["nom"]: c for c in MANIFEST["capacites"]}


class _Rep:
    def __init__(self, code=200, data=None):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d


@pytest.fixture
def faux_core(monkeypatch):
    """Remplace l'appel au core : enregistre (méthode, chemin, json) et rejoue des réponses."""
    appels, reponses = [], {}

    async def faux(client, methode, chemin, **kw):
        appels.append((methode, chemin, kw.get("json")))
        return reponses.get((methode, chemin), _Rep(200, {}))

    monkeypatch.setattr(main, "_appel_protege", faux)
    return appels, reponses


@pytest.fixture
def http():
    return TestClient(main.app)


def test_suppressions_sont_destructives_et_actions():
    for nom in ("forge_agent_supprimer", "forge_document_supprimer",
                "forge_facture_supprimer", "forge_crm_supprimer"):
        assert CAPS[nom]["methode"] == "DELETE"
        assert CAPS[nom]["action"] is True
        assert CAPS[nom]["sensibilite"] == "destructif"


def test_lectures_sans_action():
    for nom in ("forge_agents_lister", "forge_agent_lire", "forge_documents_lister",
                "forge_facture_lire", "forge_paiement_plans", "forge_relances_journal"):
        assert CAPS[nom]["action"] is False


def test_facture_emise_ne_se_supprime_pas(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/f1")] = _Rep(200, {"type": "facture", "statut": "envoyée", "numero": "FACT-1"})
    r = http.delete("/facturation/f1")
    assert r.status_code == 409
    assert not any(m == "DELETE" for m, _, _ in appels)


def test_brouillon_se_supprime(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/f1")] = _Rep(200, {"type": "facture", "statut": "brouillon", "numero": "FACT-1"})
    assert http.delete("/facturation/f1").status_code == 200
    assert ("DELETE", "/api/facturation/f1", None) in appels


def test_facture_emise_fond_verrouille_mais_notes_ok(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/f1")] = _Rep(200, {"type": "facture", "statut": "payée", "numero": "FACT-1"})
    rep[("PATCH", "/api/facturation/f1")] = _Rep(200, {"id": "f1", "numero": "FACT-1"})
    assert http.post("/facturation/f1/modifier", json={"client": "X"}).status_code == 409
    assert http.post("/facturation/f1/modifier", json={"notes": "merci"}).status_code == 200
    assert ("PATCH", "/api/facturation/f1", {"notes": "merci"}) in appels


def test_devis_reste_libre(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/d1")] = _Rep(200, {"type": "devis", "statut": "envoyée", "numero": "DEVIS-1"})
    rep[("PATCH", "/api/facturation/d1")] = _Rep(200, {"id": "d1"})
    r = http.post("/facturation/d1/modifier", json={"lignes": [{"description": "x", "prix_unitaire": 10}]})
    assert r.status_code == 200
    charge = [j for m, c, j in appels if m == "PATCH"][0]
    assert charge["lignes"][0]["prixUnitaire"] == 10


def test_agent_creer_actif_enchaine_un_patch(http, faux_core):
    appels, rep = faux_core
    rep[("POST", "/api/agent-factory")] = _Rep(200, {"id": "a1", "nom": "Zoé", "statut": "draft"})
    rep[("PATCH", "/api/agent-factory/a1")] = _Rep(200, {"id": "a1", "nom": "Zoé", "statut": "active"})
    r = http.post("/agents/definitions", json={"nom": "Zoé", "statut": "active"})
    assert r.status_code == 200 and r.json()["statut"] == "active"
    assert ("PATCH", "/api/agent-factory/a1", {"statut": "active"}) in appels


def test_agent_validations(http, faux_core):
    assert http.post("/agents/definitions", json={}).status_code == 422
    assert http.post("/agents/definitions", json={"nom": "a", "niveau": "ultra"}).status_code == 422
    assert http.post("/agents/definitions/a1", json={}).status_code == 422
    assert http.post("/agents/definitions/a1", json={"statut": "zombie"}).status_code == 422


def test_documents_chercher_reste_prioritaire_sur_documents_id():
    # /documents/chercher doit être déclarée AVANT /documents/{doc_id}, sinon « chercher » = un id.
    chemins = [r.path for r in main.app.routes if hasattr(r, "path")]
    assert chemins.index("/documents/chercher") < chemins.index("/documents/{doc_id}")


# ── lot 2 : poles, KB, contrats, OKR ─────────────────────────────────────────────

def test_lot2_suppressions_destructives_et_signature_engageante():
    for nom in ("forge_kb_supprimer", "forge_contrat_supprimer", "forge_okr_supprimer",
                "forge_contrat_signer"):
        assert CAPS[nom]["sensibilite"] == "destructif" and CAPS[nom]["action"] is True


def test_envois_sont_sensibles():
    assert CAPS["forge_facture_envoyer"]["sensibilite"] == "donnees"
    assert CAPS["forge_relances_envoyer"]["sensibilite"] == "donnees"


def test_contrat_signe_uniquement_via_signer(http, faux_core):
    appels, _ = faux_core
    r = http.post("/contrats/c1/modifier", json={"statut": "signe"})
    assert r.status_code == 422 and not appels
    assert http.post("/contrats/c1/signer", json={}).status_code == 422


def test_corps_filtre_sur_liste_blanche(http, faux_core):
    appels, rep = faux_core
    rep[("POST", "/api/poles/p1/okrs")] = _Rep(200, {"id": "o1", "titre": "T"})
    http.post("/poles/p1/okrs", json={"titre": "T", "user_id": "pirate", "periode": "T1"})
    assert ("POST", "/api/poles/p1/okrs", {"titre": "T", "periode": "T1"}) in appels


def test_kb_modifier_exige_un_champ_et_renvoie_404(http, faux_core):
    appels, rep = faux_core
    assert http.post("/kb/a1/modifier", json={}).status_code == 422
    rep[("PATCH", "/api/kb/articles/a1")] = _Rep(404, {})
    assert http.post("/kb/a1/modifier", json={"titre": "x"}).status_code == 404


def test_poles_lister_expose_pole_id(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/poles")] = _Rep(200, [{"id": "p1", "nom": "Ventes", "ventureId": "v1"}])
    d = http.get("/poles").json()
    assert d["poles"][0]["id"] == "p1" and d["poles"][0]["venture_id"] == "v1"


def test_okr_resultat_cle_maj_passe_la_valeur(http, faux_core):
    appels, rep = faux_core
    rep[("PATCH", "/api/kr/k1")] = _Rep(200, {"id": "k1", "valeurActuelle": 40})
    assert http.post("/resultats-cles/k1/modifier", json={"valeurActuelle": 40}).status_code == 200
    assert ("PATCH", "/api/kr/k1", {"valeurActuelle": 40}) in appels
