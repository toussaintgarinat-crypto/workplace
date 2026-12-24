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


def test_poles_lister_expose_pole_id_par_structure(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/ventures")] = _Rep(200, [{"id": "v1", "nom": "Atelier"}, {"id": "v2", "nom": "Studio"}])
    rep[("GET", "/api/ventures/v1/poles")] = _Rep(200, [{"id": "p1", "nom": "Ventes", "type": "sales"}])
    rep[("GET", "/api/ventures/v2/poles")] = _Rep(200, [{"id": "p2", "nom": "Ops", "type": "ops"}])
    d = http.get("/poles").json()
    assert d["total"] == 2 and d["poles"][0] == {"id": "p1", "nom": "Ventes", "description": None, "type": "sales",
                                                  "venture_id": "v1", "venture_nom": "Atelier"}
    seul = http.get("/poles", params={"venture_id": "v2"}).json()
    assert [p["id"] for p in seul["poles"]] == ["p2"]
    assert http.get("/poles", params={"venture_id": "../x"}).status_code == 422


def test_okr_resultat_cle_maj_passe_la_valeur(http, faux_core):
    appels, rep = faux_core
    rep[("PATCH", "/api/kr/k1")] = _Rep(200, {"id": "k1", "valeurActuelle": 40})
    assert http.post("/resultats-cles/k1/modifier", json={"valeurActuelle": 40}).status_code == 200
    assert ("PATCH", "/api/kr/k1", {"valeurActuelle": 40}) in appels


# ── lot 3 : calendrier, sprints/tâches, veille, webhooks, automatisations ────────

def test_lot3_suppressions_destructives():
    for nom in ("forge_evenement_supprimer", "forge_sprint_supprimer", "forge_tache_supprimer",
                "forge_veille_source_supprimer", "forge_webhook_supprimer",
                "forge_automatisation_supprimer"):
        assert CAPS[nom]["sensibilite"] == "destructif" and CAPS[nom]["methode"] == "DELETE"


def test_webhooks_sont_un_canal_de_sortie_sensible():
    for nom in ("forge_webhook_creer", "forge_webhook_modifier"):
        assert CAPS[nom]["sensibilite"] in ("donnees", "destructif")


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x", "http://localhost/x", "http://gateway:5100/", "http://169.254.169.254/",
    "http://192.168.1.89/", "http://10.0.0.5/", "http://[::1]/", "file:///etc/passwd", "ftp://x.fr/",
])
def test_veille_refuse_les_cibles_internes(http, faux_core, url):
    appels, _ = faux_core
    r = http.post("/veille/sources", json={"nom": "x", "url": url})
    assert r.status_code == 422 and not appels


def test_webhook_exige_https_et_cible_publique(http, faux_core):
    appels, _ = faux_core
    assert http.post("/webhooks", json={"nom": "x", "url": "http://example.com/h"}).status_code == 422
    assert http.post("/webhooks", json={"nom": "x", "url": "https://127.0.0.1/h"}).status_code == 422
    assert not appels


def test_url_publique_acceptee(http, faux_core, monkeypatch):
    appels, rep = faux_core

    async def fausse_resolution(self, hote, port, **kw):
        return [(2, 1, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr("asyncio.BaseEventLoop.getaddrinfo", fausse_resolution)
    rep[("POST", "/api/webhooks")] = _Rep(200, {"id": "w1", "nom": "x", "secret": "s3cr3t"})
    r = http.post("/webhooks", json={"nom": "x", "url": "https://example.com/h", "secret": "x"})
    assert r.status_code == 200 and "secret" not in r.json()
    assert appels[-1][2] == {"nom": "x", "url": "https://example.com/h"}  # secret du corps non transmis


def test_webhooks_lister_masque_le_secret(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/webhooks")] = _Rep(200, [{"id": "w1", "nom": "x", "secret": "s3cr3t"}])
    assert "secret" not in http.get("/webhooks").json()["webhooks"][0]


def test_tache_renomme_les_champs_snake_vers_camel(http, faux_core):
    appels, rep = faux_core
    rep[("PATCH", "/api/tasks/t1")] = _Rep(200, {"id": "t1", "titre": "T"})
    http.post("/taches/t1/modifier", json={"statut": "termine", "assigne_a": "Zoé", "sprint_id": "s1"})
    assert ("PATCH", "/api/tasks/t1", {"statut": "termine", "assigneA": "Zoé", "sprintId": "s1"}) in appels


def test_evenement_exige_titre_et_date(http, faux_core):
    assert http.post("/calendrier", json={"titre": "x"}).status_code == 422
    assert http.post("/calendrier", json={"dateDebut": "2027-01-01"}).status_code == 422


def test_gestion_avancee_differee_derriere_competence_charger():
    """~60 outils d'un coup noieraient le contexte du LLM : tout ce que S265 ajoute est de
    niveau 1 (chargé à la demande, S90) ; les capacités historiques restent au niveau 0."""
    historiques = {"forge_rag_chercher", "forge_factures_lister", "forge_crm_lister",
                   "forge_paiement_etat", "forge_relances_apercu", "forge_rag_ingerer",
                   "forge_lancer_agent", "forge_facture_creer", "forge_crm_creer"}
    for nom in historiques:
        assert CAPS[nom].get("niveau", 0) == 0
    s265 = [c for n, c in CAPS.items() if n.startswith("forge_") and c.get("niveau") == 1]
    assert len(s265) >= 60


def test_kb_lister_forme_reelle_du_core(http, faux_core):
    """Forme constatée LIVE sur le HP (2026-12-03) : {articles:[…], stats:{…}} — pas `items`."""
    _, rep = faux_core
    rep[("GET", "/api/kb/articles")] = _Rep(200, {
        "articles": [{"id": "a1", "titre": "Procédure", "tags": [], "isPinned": True, "isPublic": False,
                      "contenu": "…"}],
        "stats": {"total": "1", "publics": "0", "epingles": "1"}})
    d = http.get("/kb").json()
    assert d["total"] == 1 and d["articles"][0]["titre"] == "Procédure" and d["articles"][0]["epingle"] is True


# ── lot 4 : table de gestion.py (ventures, pôles, agents fin, audit, suivi, IMAP, mémoire…) ──

import gestion  # noqa: E402


def test_table_et_manifeste_ne_divergent_pas():
    """Une capacité sans route = 404 à chaque appel ; une route sans capacité = invisible."""
    chemins = {(r.path, m) for r in main.app.routes if hasattr(r, "methods") for m in r.methods}
    for sp in gestion.SPECS:
        cap = CAPS[sp.nom]
        assert cap == sp.entree_manifeste(), f"{sp.nom} : manifeste à régénérer (python gestion.py)"
        assert (gestion.PREFIXE + sp.chemin, sp.m) in chemins, f"{sp.nom} : route absente"


def test_lot4_est_differe_et_les_suppressions_destructives():
    for sp in gestion.SPECS:
        assert CAPS[sp.nom]["niveau"] == 1
        if sp.m == "DELETE":
            assert CAPS[sp.nom]["sensibilite"] == "destructif"
        if sp.m == "GET":
            assert CAPS[sp.nom]["action"] is False


def test_reglages_de_securite_exigent_approbation():
    for nom in ("forge_agent_autonomie_definir", "forge_audit_deployer", "forge_venture_supprimer", "forge_dag_importer"):
        assert CAPS[nom]["sensibilite"] == "destructif"
    for nom in ("forge_imap_ajouter", "forge_venture_suppression_demander", "forge_social_ajouter"):
        assert CAPS[nom]["sensibilite"] == "donnees"


def test_chemins_de_gestion_ne_collisionnent_pas_avec_les_routes_internes(http):
    assert all(sp.chemin and gestion.PREFIXE + sp.chemin != "/ventures/{vid}" for sp in gestion.SPECS)
    assert not any(c["chemin"] in ("/ventures/{vid}", "/ventures/{id}") for c in MANIFEST["capacites"])


def test_identifiant_de_chemin_borne(http, faux_core):
    appels, _ = faux_core
    assert http.get("/gestion/ventures/..").status_code in (404, 422)
    assert http.get("/gestion/ventures/a%20b/dossier").status_code == 422
    assert not appels


def test_venture_supprimer_exige_le_code_et_le_transmet(http, faux_core):
    appels, rep = faux_core
    assert http.request("DELETE", "/gestion/ventures/v1", json={}).status_code == 422
    rep[("DELETE", "/api/ventures/v1")] = _Rep(200, {"ok": True})
    r = http.request("DELETE", "/gestion/ventures/v1", json={"code": "123456", "x": "ignoré"})
    assert r.status_code == 200
    assert ("DELETE", "/api/ventures/v1", {"code": "123456"}) in appels


def test_deploiement_force_le_mode_parc(http, faux_core):
    """Le LLM ne peut pas imposer serverMode=custom (clé SSH brute) : l'adaptateur le fixe."""
    appels, rep = faux_core
    rep[("POST", "/api/audit/m1/deploy")] = _Rep(200, {"ok": True})
    r = http.post("/gestion/audits/m1/deployer", json={
        "serverId": "s1", "domainMode": "manual", "adminEmail": "a@b.fr", "adminPassword": "motdepasse1",
        "serverMode": "custom", "sshKey": "-----BEGIN", "serverIp": "1.2.3.4"})
    assert r.status_code == 200
    envoye = [j for m, c, j in appels if c == "/api/audit/m1/deploy"][0]
    assert envoye["serverMode"] == "parc" and "sshKey" not in envoye and "serverIp" not in envoye


def test_chat_injecte_la_session_du_chemin(http, faux_core):
    appels, rep = faux_core
    rep[("POST", "/api/chat")] = _Rep(200, {"reply": "salut"})
    http.post("/gestion/conversations/c9/envoyer", json={"content": "yo", "sessionId": "pirate"})
    assert ("POST", "/api/chat", {"content": "yo", "sessionId": "c9"}) in appels


def test_secrets_masques_a_toute_profondeur(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/poles/p1/social")] = _Rep(200, [{"id": "1", "nom": "x", "config": {"apiKey": "AAA", "page": "ok", "n": {"access_token": "T"}}}])
    d = http.get("/gestion/poles/p1/social").json()["resultats"][0]
    assert d["config"]["apiKey"] == "***" and d["config"]["n"]["access_token"] == "***" and d["config"]["page"] == "ok"


def test_enum_requis_et_modif_vide(http, faux_core):
    appels, _ = faux_core
    assert http.post("/gestion/agents/a1/autonomie", json={"niveau": "N9"}).status_code == 422
    assert http.post("/gestion/agents/a1/autonomie", json={}).status_code == 422
    assert http.post("/gestion/poles/p1/modifier", json={}).status_code == 422
    assert http.post("/gestion/poles/p1/modifier", json={"type": "nimporte"}).status_code == 422
    assert not appels


def test_patch_introuvable_renvoie_404(http, faux_core):
    _, rep = faux_core
    rep[("PATCH", "/api/poles/p1")] = _Rep(200, None)
    assert http.post("/gestion/poles/p1/modifier", json={"nom": "x"}).status_code == 404


def test_liste_et_query_params(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/sessions")] = _Rep(200, [{"id": "s1"}])
    d = http.get("/gestion/conversations", params={"poleId": "p1", "inconnu": "x"}).json()
    assert d["total"] == 1
    assert appels[-1][0] == "GET"


def test_secret_masque_dans_un_json_serialise_en_chaine(http, faux_core):
    """Constaté LIVE (HP, 2026-12-03) : le core renvoie `config` comme chaîne JSON."""
    _, rep = faux_core
    rep[("GET", "/api/poles/p1/social")] = _Rep(200, [{"id": "1", "config": '{"apiKey": "SECRET123", "page": "p"}'}])
    cfg = http.get("/gestion/poles/p1/social").json()["resultats"][0]["config"]
    assert "SECRET123" not in cfg and "***" in cfg and '"page": "p"' in cfg


# ── TVA modifiable ────────────────────────────────────────────────────────────────

def _devis(lignes, taux=20, statut="brouillon", type_="devis"):
    return _Rep(200, {"type": type_, "statut": statut, "numero": "X-1", "tvaRaux": taux,
                      "lignes": json.dumps(lignes)})


def test_changer_la_tva_reapplique_le_taux_a_toutes_les_lignes(http, faux_core):
    """Le core calcule les totaux d'après le `tva` de CHAQUE ligne : fixer seulement le défaut du
    document ne recalculerait rien."""
    appels, rep = faux_core
    rep[("GET", "/api/facturation/d1")] = _devis([{"description": "a", "quantite": 2, "prixUnitaire": 50, "tva": 20},
                                                 {"description": "b", "quantite": 1, "prixUnitaire": 10, "tva": 5.5}])
    rep[("PATCH", "/api/facturation/d1")] = _Rep(200, {"id": "d1", "numero": "X-1"})
    assert http.post("/facturation/d1/modifier", json={"tva_taux": 10}).status_code == 200
    envoye = [j for m, c, j in appels if m == "PATCH"][0]
    assert [l["tva"] for l in envoye["lignes"]] == [10.0, 10.0]
    assert envoye["lignes"][0]["quantite"] == 2 and envoye["lignes"][0]["prixUnitaire"] == 50  # reste intact
    assert envoye["tvaRaux"] == 10.0 and envoye["tvaTaux"] == 10.0  # colonne persistée, tout core


def test_nouvelles_lignes_reprennent_le_taux_du_document_pas_20(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/d1")] = _devis([{"description": "a", "prixUnitaire": 1}], taux=5.5)
    rep[("PATCH", "/api/facturation/d1")] = _Rep(200, {"id": "d1"})
    http.post("/facturation/d1/modifier", json={"lignes": [{"description": "n", "prix_unitaire": 100}]})
    envoye = [j for m, c, j in appels if m == "PATCH"][0]
    assert envoye["lignes"][0]["tva"] == 5.5 and envoye["tvaRaux"] == 5.5


def test_tva_validations(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/d1")] = _devis([{"description": "a", "prixUnitaire": 1}])
    assert http.post("/facturation/d1/modifier", json={"tva_taux": 150}).status_code == 422
    assert http.post("/facturation/d1/modifier", json={"tva_taux": "abc"}).status_code == 422
    rep[("GET", "/api/facturation/d2")] = _devis([])
    assert http.post("/facturation/d2/modifier", json={"tva_taux": 10}).status_code == 422
    assert not [1 for m, *_ in appels if m == "PATCH"]


def test_tva_d_une_facture_emise_reste_verrouillee(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/f1")] = _devis([{"description": "a", "prixUnitaire": 1}], statut="envoyée", type_="facture")
    assert http.post("/facturation/f1/modifier", json={"tva_taux": 10}).status_code == 409
    assert not [1 for m, *_ in appels if m == "PATCH"]


def test_tva_zero_est_une_valeur_valide(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/facturation/d1")] = _devis([{"description": "a", "prixUnitaire": 1}])
    rep[("PATCH", "/api/facturation/d1")] = _Rep(200, {"id": "d1"})
    assert http.post("/facturation/d1/modifier", json={"tva_taux": 0}).status_code == 200
    assert [j for m, c, j in appels if m == "PATCH"][0]["lignes"][0]["tva"] == 0.0


# ── S266 : plusieurs structures (facturation, CRM, identité d'émetteur) ───────────

V1, V2 = "v1", "v2"
DEUX_STRUCTURES = [{"id": V1, "nom": "Atelier Bois"}, {"id": V2, "nom": "Studio Image"}]


def _poles(rep, vid, pole):
    rep[("GET", f"/api/ventures/{vid}/poles")] = _Rep(200, [{"id": pole, "type": "sales"}, {"id": "autre", "type": "ops"}])


def test_facture_rangee_dans_sa_structure(http, faux_core):
    appels, rep = faux_core
    rep[("GET", f"/api/ventures/{V1}/poles")] = _Rep(200, [{"id": "pole-ops", "type": "ops"}, {"id": "pole-v1", "type": "sales"}])
    rep[("POST", "/api/facturation")] = _Rep(200, {"id": "f1", "numero": "FACT-AB-2026-0001", "clientNom": "C", "totalTtc": 12})
    r = http.post("/facturation", json={"client": "C", "lignes": [{"description": "x", "prix_unitaire": 10}], "venture_id": V1})
    assert r.status_code == 200
    envoye = [j for m, c, j in appels if (m, c) == ("POST", "/api/facturation")][0]
    assert envoye["poleId"] == "pole-v1" and "venture_id" not in envoye


def test_plusieurs_structures_sans_venture_id_refuse_de_deviner(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/ventures")] = _Rep(200, DEUX_STRUCTURES)
    r = http.post("/facturation", json={"client": "C", "lignes": [{"description": "x", "prix_unitaire": 1}]})
    assert r.status_code == 422 and "venture_id" in r.json()["detail"] and "Atelier Bois" in r.json()["detail"]
    assert http.post("/crm", json={"nom": "P"}).status_code == 422
    assert http.get("/crm").status_code == 422
    assert not [1 for m, *_ in appels if m == "POST"]


def test_une_seule_structure_garde_le_comportement_historique(http, faux_core):
    appels, rep = faux_core
    rep[("GET", "/api/ventures")] = _Rep(200, [{"id": V1, "nom": "Workplace"}])
    rep[("POST", "/api/facturation")] = _Rep(200, {"id": "f1", "numero": "FACT-2026-0001", "clientNom": "C"})
    assert http.post("/facturation", json={"client": "C", "lignes": [{"description": "x", "prix_unitaire": 1}]}).status_code == 200
    envoye = [j for m, c, j in appels if (m, c) == ("POST", "/api/facturation")][0]
    assert "poleId" not in envoye


def test_venture_id_invalide_refuse(http, faux_core):
    assert http.post("/facturation", json={"client": "C", "lignes": [{"description": "x"}], "venture_id": "../x"}).status_code == 422
    assert http.get("/facturation", params={"venture_id": "a b"}).status_code == 422


def test_lister_par_structure_recalcule_le_ca(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/facturation")] = _Rep(200, {"items": [
        {"id": "1", "numero": "A", "type": "facture", "statut": "payée", "totalTtc": 100, "poleId": "p1"},
        {"id": "2", "numero": "B", "type": "facture", "statut": "envoyée", "totalTtc": 50, "poleId": "p1"},
        {"id": "3", "numero": "C", "type": "facture", "statut": "payée", "totalTtc": 999, "poleId": "p2"},
        {"id": "4", "numero": "D", "type": "devis", "statut": "brouillon", "totalTtc": 7, "poleId": None}],
        "stats": {"caTotal": 1099, "caEnAttente": 50, "nbFactures": 3, "nbDevis": 1}})
    rep[("GET", "/api/ventures")] = _Rep(200, DEUX_STRUCTURES)
    rep[("GET", f"/api/ventures/{V1}/poles")] = _Rep(200, [{"id": "p1"}])
    rep[("GET", f"/api/ventures/{V2}/poles")] = _Rep(200, [{"id": "p2"}])
    d = http.get("/facturation", params={"venture_id": V1}).json()
    assert [x["numero"] for x in d["documents"]] == ["A", "B"]
    assert d["ca"] == {"encaisse": 100, "en_attente": 50, "nb_factures": 2, "nb_devis": 0}
    tout = http.get("/facturation").json()
    assert tout["total"] == 4 and tout["ca"]["encaisse"] == 1099          # CA global inchangé
    par_num = {x["numero"]: x["venture_id"] for x in tout["documents"]}
    assert par_num == {"A": V1, "B": V1, "C": V2, "D": None}


def test_crm_range_dans_le_pole_de_la_structure(http, faux_core):
    appels, rep = faux_core
    _poles(rep, V2, "pole-v2")
    rep[("POST", "/api/poles/pole-v2/crm")] = _Rep(200, {"id": "l1", "nom": "P", "statut": "prospect"})
    assert http.post("/crm", json={"nom": "P", "venture_id": V2}).status_code == 200
    assert ("POST", "/api/poles/pole-v2/crm", {"nom": "P"}) in appels


def _venture(profil=None, nom="Atelier Bois"):
    return _Rep(200, {"id": V1, "nom": nom, "profilEntreprise": profil or {}})


def test_emetteur_definir_fusionne_sans_toucher_au_reste_du_profil(http, faux_core):
    appels, rep = faux_core
    rep[("GET", f"/api/ventures/{V1}")] = _venture({"organisation": "x", "clients": ["a"], "emetteur": {"ville": "Toulouse", "iban": "FR7630006000011234567890189"}})
    rep[("PATCH", f"/api/ventures/{V1}")] = _Rep(200, {"id": V1})
    r = http.post(f"/gestion/ventures/{V1}/emetteur", json={
        "siret": "123 456 789 01234", "adresse": "1 rue X", "iban": "", "inconnu": "ignoré"})
    assert r.status_code == 200
    profil = [j for m, c, j in appels if m == "PATCH"][0]["profilEntreprise"]
    assert profil["organisation"] == "x" and profil["clients"] == ["a"]           # reste intact
    assert profil["emetteur"] == {"ville": "Toulouse", "siret": "12345678901234", "adresse": "1 rue X"}  # iban retiré


def test_emetteur_validations(http, faux_core):
    appels, rep = faux_core
    rep[("GET", f"/api/ventures/{V1}")] = _venture()
    for mauvais in ({"siret": "123"}, {"tva_intracom": "1"}, {"iban": "nimporte"}, {"prefixe_facture": "***"}, {}):
        assert http.post(f"/gestion/ventures/{V1}/emetteur", json=mauvais).status_code == 422
    assert not [1 for m, *_ in appels if m == "PATCH"]


def test_emetteur_lire_dit_ce_qui_manque(http, faux_core):
    _, rep = faux_core
    rep[("GET", f"/api/ventures/{V1}")] = _venture({"emetteur": {"siret": "12345678901234"}})
    d = http.get(f"/gestion/ventures/{V1}/emetteur").json()
    assert d["manquants"] == ["adresse"] and d["pret_a_facturer"] is False
    assert d["emetteur"]["raison_sociale"] == "Atelier Bois"        # retombe sur le nom de la venture
    assert "profil" not in d


def test_facture_lire_expose_la_structure_et_son_emetteur(http, faux_core):
    _, rep = faux_core
    rep[("GET", "/api/facturation/f1")] = _Rep(200, {"id": "f1", "numero": "N", "poleId": "p1", "lignes": "[]"})
    rep[("GET", "/api/ventures")] = _Rep(200, DEUX_STRUCTURES)
    rep[("GET", f"/api/ventures/{V1}/poles")] = _Rep(200, [{"id": "p1"}])
    rep[("GET", f"/api/ventures/{V2}/poles")] = _Rep(200, [])
    rep[("GET", f"/api/ventures/{V1}")] = _venture({"emetteur": {"siret": "12345678901234", "adresse": "x"}})
    d = http.get("/facturation/f1").json()
    assert d["venture_id"] == V1 and d["emetteur_manquant"] == [] and d["emetteur"]["siret"] == "12345678901234"


def test_manifeste_s266():
    for nom in ("forge_factures_lister", "forge_facture_creer", "forge_crm_lister", "forge_crm_creer"):
        assert "venture_id" in CAPS[nom]["params"]
    assert CAPS["forge_venture_emetteur_definir"]["sensibilite"] == "donnees"
    assert CAPS["forge_venture_emetteur_lire"]["action"] is False
    assert "SIRET" in CAPS["forge_facture_envoyer"]["description"]


def test_tva_lecture_simulation_encaissement_mais_jamais_la_bascule():
    assert CAPS["forge_tva_suivi"]["action"] is False
    assert CAPS["forge_tva_simuler"]["action"] is False and "sensibilite" not in CAPS["forge_tva_simuler"]
    assert CAPS["forge_tva_encaissement_ajouter"]["sensibilite"] == "donnees"
    assert not any("bascule" in c["chemin"] or "retour" in c["chemin"] for c in CAPS.values()
                   if c["chemin"].startswith("/gestion/tva"))


def test_creation_de_facture_sans_tva_imposee_par_l_adaptateur(faux_core, http, monkeypatch):
    appels, reponses = faux_core
    reponses[("POST", "/api/facturation")] = _Rep(201, {"numero": "F1", "totalTtc": 100})

    async def sans_structure(client, venture_id):
        return None

    monkeypatch.setattr(main, "_structure_cible", sans_structure)
    r = http.post("/facturation", json={"client": "C", "lignes": [{"description": "A", "prix_unitaire": 100}]})
    assert r.status_code == 200
    charge = appels[-1][2]
    assert charge["tvaTaux"] is None and charge["lignes"][0]["tva"] is None
