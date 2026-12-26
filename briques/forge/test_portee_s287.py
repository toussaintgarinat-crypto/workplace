"""S287 — porte fermée : avec `X-Entreprise`, l'adaptateur ne touche qu'aux données de cette
structure ; toute route non déclarée est refusée."""
import json
import re
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import main
import portee

MANIFEST = json.loads((Path(__file__).parent / "manifest.json").read_text())
CAPS = {c["nom"]: c for c in MANIFEST["capacites"]}
OUVERTES = {n: c for n, c in CAPS.items() if c.get("entreprise")}
EN_A = {"X-Entreprise": "vA"}


class _Rep:
    def __init__(self, code=200, data=None):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d


def _monde():
    """Deux structures, un objet de chaque type dans chacune."""
    core = {("GET", "/api/ventures"): [{"id": "vA", "nom": "A"}, {"id": "vB", "nom": "B"}]}
    factures = []
    for x in "AB":
        p = f"p{x}"
        core[("GET", f"/api/ventures/v{x}/poles")] = [{"id": p, "type": "sales"}]
        core[("GET", f"/api/poles/{p}/crm")] = [{"id": f"lead{x}", "nom": x}]
        core[("GET", f"/api/poles/{p}/contrats")] = [{"id": f"ct{x}"}]
        core[("GET", f"/api/poles/{p}/okrs")] = [{"id": f"okr{x}", "keyResults": [{"id": f"kr{x}"}]}]
        core[("GET", f"/api/poles/{p}/sprints")] = [{"id": f"sp{x}"}]
        core[("GET", f"/api/poles/{p}/tasks")] = [{"id": f"tk{x}"}]
        core[("GET", f"/api/poles/{p}/budget")] = {"entries": [{"id": f"bg{x}"}]}
        core[("GET", f"/api/poles/{p}/forecast")] = [{"id": f"pv{x}"}]
        factures.append({"id": f"f{x}", "poleId": p, "type": "devis", "statut": "brouillon"})
        core[("GET", f"/api/facturation/f{x}")] = factures[-1]
    core[("GET", "/api/facturation")] = {"items": factures, "stats": {}}
    return core


@pytest.fixture
def faux_core(monkeypatch):
    core, appels, pannes = _monde(), [], set()

    async def faux(client, methode, chemin, **kw):
        appels.append((methode, chemin))
        if chemin in pannes:
            raise HTTPException(503, "core injoignable")
        return _Rep(200, core.get((methode, chemin), {"id": "neuf"}))

    monkeypatch.setattr(main, "_appel_protege", faux)
    return appels, pannes


@pytest.fixture
def http():
    return TestClient(main.app, raise_server_exceptions=False)


def _gabarit(chemin):
    return re.sub(r"\{[^}]+\}", "{}", chemin)


def test_manifeste_et_portee_concordent():
    declarees = {(c["methode"], _gabarit(c["chemin"])) for c in OUVERTES.values()}
    verrouillees = {(m, _gabarit(c)) for m, c in portee.PORTEE}
    internes = {(m, _gabarit(c)) for m, c in portee.PORTEE if (m, c) in portee.INTERNES}
    assert declarees == verrouillees - internes
    routes = {(m, r.path) for r in main.app.routes for m in getattr(r, "methods", set())}
    assert set(portee.PORTEE) <= routes


def test_les_capacites_attendues_sont_ouvertes():
    attendues = """factures_lister crm_lister poles_lister relances_apercu relances_journal
    facture_creer crm_creer crm_importer_lot relances_envoyer venture_lire venture_poles
    venture_emetteur_lire venture_emetteur_definir tva_suivi tva_simuler tva_encaissement_ajouter
    facture_lire facture_modifier facture_statut facture_transformer facture_envoyer
    facture_supprimer crm_modifier crm_supprimer contrats_lister contrat_creer contrat_modifier
    contrat_signer contrat_supprimer okr_lister okr_creer okr_modifier okr_supprimer
    okr_resultat_ajouter okr_resultat_maj sprints_lister sprint_creer sprint_modifier
    sprint_supprimer taches_lister tache_creer tache_modifier tache_supprimer
    venture_dossier venture_pole_creer pole_lire budget_lister budget_ajouter budget_supprimer
    previsions_lister prevision_ajouter prevision_supprimer""".split()
    assert set(OUVERTES) == {"forge_" + n for n in attendues}
    for nom, cap in OUVERTES.items():
        inj = cap["entreprise"]
        assert inj is True or inj in cap["params"], nom


def test_route_non_declaree_refusee(http, faux_core):
    assert http.get("/kb", headers=EN_A).status_code == 403
    assert http.get("/paiement/plans", headers=EN_A).status_code == 403
    assert http.get("/kb").status_code == 200


# Pour chaque capacité : comment désigner « chez x » (chemin, requête, corps).
_OBJET = {"factures": "f", "facture": "f", "crm": "lead", "contrat": "ct", "okr": "okr",
          "sprint": "sp", "tache": "tk", "budget": "bg", "prevision": "pv", "pole": "p"}
_CORPS = {
    "forge_facture_creer": {"client": "C", "lignes": [{"description": "x", "prix_unitaire": 1}]},
    "forge_facture_modifier": {"notes": "n"},
    "forge_facture_statut": {"statut": "envoyée"},
    "forge_crm_creer": {"nom": "N"},
    "forge_crm_importer_lot": {"prospects": [{"nom": "N"}]},
    "forge_tva_simuler": {"montantHt": 1, "jour": "2027-04-01"},
    "forge_tva_encaissement_ajouter": {"jour": "2027-04-01", "montantTtc": 1},
    "forge_tache_creer": {"titre": "t"}, "forge_tache_modifier": {"titre": "t"},
    "forge_venture_pole_creer": {"nom": "N"},
    "forge_budget_ajouter": {"label": "l", "montant": 12, "type": "depense"},
    "forge_prevision_ajouter": {"anneeMois": "2027-01", "montant": 1},
}


def _appeler(http, nom, x):
    cap = OUVERTES[nom]
    inj = cap["entreprise"]
    court = nom.removeprefix("forge_")
    chemin = cap["chemin"].replace("{pole_id}", f"p{x}")
    if "{id}" in chemin:
        if inj == "id":
            ident = f"v{x}"
        elif chemin.startswith("/resultats-cles"):
            ident = f"kr{x}"
        else:
            ident = _OBJET[court.split("_")[0]] + x
        chemin = chemin.replace("{id}", ident)
    corps = dict(_CORPS.get(nom, {}))
    requete = {}
    if inj in ("venture_id", "ventureId"):
        if cap["methode"] == "GET":
            requete[inj] = f"v{x}"
        else:
            corps[inj] = f"v{x}"
            if nom == "forge_relances_envoyer":
                requete[inj] = f"v{x}"
    return http.request(cap["methode"], chemin, params=requete or None,
                        json=corps if cap["methode"] in ("POST", "PATCH") else None, headers=EN_A)


@pytest.mark.parametrize("nom", sorted(OUVERTES))
def test_objet_de_B_refuse_dans_A(http, faux_core, nom):
    appels, _ = faux_core
    r = _appeler(http, nom, "B")
    assert r.status_code == 403, r.text
    assert not [a for a in appels if a[0] != "GET"]


@pytest.mark.parametrize("nom", sorted(OUVERTES))
def test_objet_de_A_passe(http, faux_core, nom):
    r = _appeler(http, nom, "A")
    assert r.status_code != 403, r.text


def test_sprint_de_B_refuse(http, faux_core):
    appels, _ = faux_core
    for chemin in ("/poles/pA/taches", "/taches/tkA/modifier"):
        r = http.post(chemin, json={"titre": "t", "sprint_id": "spB"}, headers=EN_A)
        assert r.status_code == 403
    assert http.get("/poles/pA/taches?sprint_id=spB", headers=EN_A).status_code == 403
    assert not [a for a in appels if a[0] != "GET"]


def test_facture_de_B_dans_un_encaissement_de_A_refusee(http, faux_core):
    appels, _ = faux_core
    r = http.post("/gestion/tva/encaissements", headers=EN_A,
                  json={"ventureId": "vA", "factureId": "fB", "jour": "2027-04-01", "montantTtc": 1})
    assert r.status_code == 403
    assert not [a for a in appels if a[0] != "GET"]


def test_core_injoignable_refuse(http, faux_core):
    appels, pannes = faux_core
    pannes.add("/api/poles/pA/contrats")
    r = http.delete("/contrats/ctA", headers=EN_A)
    assert r.status_code in (403, 503)
    assert not [a for a in appels if a[0] != "GET"]


def test_venture_id_absent_refuse(http, faux_core):
    assert http.get("/facturation", headers=EN_A).status_code == 403
    assert http.post("/crm", json={"nom": "N"}, headers=EN_A).status_code == 403
    assert http.get("/facturation?venture_id=vA&venture_id=vB", headers=EN_A).status_code == 403


def test_en_tete_vide_ou_fantaisiste_refuse(http, faux_core):
    assert http.get("/facturation?venture_id=vA", headers={"X-Entreprise": ""}).status_code == 403
    assert http.get("/facturation?venture_id=../x", headers={"X-Entreprise": "../x"}).status_code == 403


def test_pdf_reserve_a_la_structure(http, faux_core):
    assert http.get("/facturation/fB/pdf", headers=EN_A).status_code == 403
    assert http.get("/facturation/fA/pdf", headers=EN_A).status_code != 403


def test_depense_avec_centimes_refusee_sans_arrondi(http, faux_core):
    appels, _ = faux_core
    r = http.post("/gestion/poles/pA/budget", headers=EN_A,
                  json={"label": "ticket", "montant": 12.5, "type": "depense"})
    assert r.status_code == 422 and "entier" in r.json()["detail"]
    assert not [a for a in appels if a[0] == "POST"]


def test_venture_modifier_reste_ferme(http, faux_core):
    assert "forge_venture_modifier" not in OUVERTES
    assert http.post("/gestion/ventures/vA/modifier", headers=EN_A, json={"nom": "x"}).status_code == 403


def test_montant_annonce_en_euros_entiers():
    cap = CAPS["forge_budget_ajouter"]
    assert cap["relayer_erreurs"] is True and "n'arrondis jamais" in cap["description"]
