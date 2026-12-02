"""Tests offline : machine d'états, idempotence, garde-fous d'envoi, webhook, adaptateur Documenso
(httpx.MockTransport : formes de requêtes), mémoire best-effort, isolation."""
import base64
import io
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

import archive
import domaine
import fournisseurs
import main
import stockage


def _pdf(pages=1, marque=0) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=595, height=842)
    w.add_metadata({"/Title": f"doc-{marque}"})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _b64(pdf: bytes) -> str:
    return base64.b64encode(pdf).decode()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("SIGNATURE_API_KEYS", raising=False)
    monkeypatch.setenv("DOCUMENSO_WEBHOOK_SECRET", "secret-test")
    monkeypatch.setenv("SIGNATURE_MODE", "dry_run")


client = TestClient(main.app)
SIG = [{"nom": "Alice", "email": "alice@example.com"}, {"nom": "Bob", "email": "bob@example.com"}]
_n = [0]


def _prep(titre="Contrat", signataires=None, pages=1):
    _n[0] += 1
    r = client.post("/signatures/preparer", json={
        "titre": titre, "signataires": signataires or SIG, "pdf_base64": _b64(_pdf(pages, _n[0])),
        "reference_dossier": "D-1"})
    assert r.status_code == 200, r.text
    return r.json()


def _hook(event, id_externe, status="PENDING", secret="secret-test", extra=""):
    corps = json.dumps({"event": event, "payload": {"envelopeId": id_externe, "status": status},
                        "createdAt": "2026-12-02T10:00:00Z", "x": extra}).encode()
    return client.post("/webhook/documenso", content=corps, headers={"X-Documenso-Secret": secret})


# ── domaine ──────────────────────────────────────────────────────
def test_transitions_strictes():
    assert domaine.transition_permise("draft", "pending_approval")
    assert not domaine.transition_permise("draft", "sending")
    assert not domaine.transition_permise("pending_approval", "sent")      # pas de raccourci
    assert not domaine.transition_permise("signed", "cancelled")
    assert not domaine.transition_permise("failed", "sending")
    with pytest.raises(domaine.TransitionInterdite):
        domaine.verifier_transition("sent", "draft")


def test_validation_signataires():
    assert domaine.valider_signataires(SIG) == []
    assert domaine.valider_signataires([]) == ["au moins un signataire requis"]
    err = domaine.valider_signataires([{"nom": "A", "email": "x"}, {"nom": "", "email": "a@b.fr"}])
    assert any("e-mail invalide" in e for e in err) and any("nom manquant" in e for e in err)
    dbl = domaine.valider_signataires([{"nom": "A", "email": "a@b.fr"}, {"nom": "B", "email": "A@B.fr"}])
    assert any("en double" in e for e in dbl)
    assert any("trop de" in e for e in domaine.valider_signataires(SIG, maximum=1))


def test_positions_signatures_dans_la_page():
    for z in domaine.positions_signatures(7):
        assert 0 <= z["positionX"] and z["positionX"] + z["width"] <= 100
        assert 0 <= z["positionY"] and z["positionY"] + z["height"] <= 100


# ── préparation ──────────────────────────────────────────────────
def test_preparer_met_en_attente_sans_envoyer():
    s = _prep(titre="Prep")
    assert s["statut"] == "pending_approval" and s["reel"] is False
    assert s["niveau_eidas"] == "simple" and "simple" in s["avertissement_eidas"].lower()
    assert client.get(s["apercu_pdf"]).content.startswith(b"%PDF")


def test_preparer_refuse_pdf_invalide_et_signataires_invalides():
    r = client.post("/signatures/preparer", json={"titre": "X", "signataires": SIG,
                                                  "pdf_base64": base64.b64encode(b"pas un pdf").decode()})
    assert r.status_code == 422
    r = client.post("/signatures/preparer", json={"titre": "X", "signataires": SIG, "pdf_base64": "@@@"})
    assert r.status_code == 422
    r = client.post("/signatures/preparer", json={"titre": "X", "signataires": [],
                                                  "pdf_base64": _b64(_pdf())})
    assert r.status_code == 422


def test_preparer_est_idempotent():
    pdf = _b64(_pdf(1, 9999))
    a = client.post("/signatures/preparer", json={"titre": "Idem", "signataires": SIG, "pdf_base64": pdf}).json()
    b = client.post("/signatures/preparer", json={"titre": "Idem", "signataires": SIG, "pdf_base64": pdf}).json()
    assert a["id"] == b["id"] and b["deja_prepare"] is True


# ── garde-fous d'envoi ───────────────────────────────────────────
def test_envoi_refuse_sans_confirmation():
    s = _prep("Sans confirme")
    assert client.post(f"/signatures/{s['id']}/envoyer", json={}).status_code == 403
    assert client.get(f"/signatures/{s['id']}").json()["statut"] == "pending_approval"


def test_envoi_simule_puis_idempotent():
    s = _prep("Envoi")
    r = client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True})
    assert r.status_code == 200 and r.json()["statut"] == "sent"
    assert r.json()["reel"] is False and r.json()["id_externe"].startswith("sim-")
    r2 = client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True})
    assert r2.json()["deja_envoye"] is True and r2.json()["id_externe"] == r.json()["id_externe"]


def test_un_seul_envoi_chez_le_prestataire(monkeypatch):
    appels = []

    class Compte(fournisseurs.ProviderSimule):
        def envoyer(self, signature, pdf):
            appels.append(1)
            return super().envoyer(signature, pdf)
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: Compte())
    s = _prep("Compte appels")
    for _ in range(3):
        client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True})
    assert len(appels) == 1


def test_document_altere_apres_apercu_refuse():
    s = _prep("Altéré")
    archive.deposer(s["id"], "document", _pdf(2, 424242))
    assert client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True}).status_code == 409


def test_echec_prestataire_passe_en_failed(monkeypatch):
    class Casse(fournisseurs.ProviderSimule):
        def envoyer(self, signature, pdf):
            raise fournisseurs.ProviderErreur("panne")
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: Casse())
    s = _prep("Panne")
    assert client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True}).status_code == 502
    assert client.get(f"/signatures/{s['id']}").json()["statut"] == "failed"


def test_mode_reel_exige_jeton_et_url(monkeypatch):
    monkeypatch.setenv("SIGNATURE_MODE", "reel")
    monkeypatch.delenv("DOCUMENSO_API_TOKEN", raising=False)
    assert fournisseurs.fournisseur().nom == "simule"          # jamais de réel sans jeton
    monkeypatch.setenv("DOCUMENSO_API_TOKEN", "api_x")
    monkeypatch.setenv("DOCUMENSO_URL", "http://documenso:3000")
    assert fournisseurs.fournisseur().nom == "documenso"


def test_annulation():
    s = _prep("Annuler")
    assert client.post(f"/signatures/{s['id']}/annuler").json()["statut"] == "cancelled"
    assert client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True}).status_code == 409


# ── webhook ──────────────────────────────────────────────────────
def _envoyee(titre):
    s = _prep(titre)
    return client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True}).json()


def test_webhook_cycle_ouvert_puis_signe_et_dedup():
    e = _envoyee("Cycle")
    assert _hook("DOCUMENT_OPENED", e["id_externe"]).status_code == 200
    assert client.get(f"/signatures/{e['id']}").json()["statut"] == "viewed"
    rejeu = _hook("DOCUMENT_OPENED", e["id_externe"])
    assert rejeu.json().get("doublon") is True                      # rejeu identique ignoré
    _hook("DOCUMENT_COMPLETED", e["id_externe"], status="COMPLETED")
    d = client.get(f"/signatures/{e['id']}").json()
    assert d["statut"] == "signed" and d["termine_le"]
    # simulé : pas de PDF signé réel → disponible False, mais pas d'erreur
    assert client.get(f"/signatures/{e['id']}/signe").json()["disponible"] is False


def test_webhook_pas_de_regression_apres_etat_terminal():
    e = _envoyee("Terminal")
    _hook("DOCUMENT_COMPLETED", e["id_externe"], status="COMPLETED")
    r = _hook("DOCUMENT_OPENED", e["id_externe"], extra="autre")
    assert r.json().get("ignore") is True
    assert client.get(f"/signatures/{e['id']}").json()["statut"] == "signed"


def test_webhook_refus_et_evenement_partiel():
    e = _envoyee("Refus")
    _hook("DOCUMENT_SIGNED", e["id_externe"], extra="partiel")       # progrès partiel : statut inchangé
    assert client.get(f"/signatures/{e['id']}").json()["statut"] == "sent"
    _hook("DOCUMENT_REJECTED", e["id_externe"], status="REJECTED")
    assert client.get(f"/signatures/{e['id']}").json()["statut"] == "declined"


def test_webhook_secret_invalide_401_et_absent_503(monkeypatch):
    assert _hook("DOCUMENT_OPENED", "x", secret="faux").status_code == 401
    assert client.post("/webhook/documenso", content=b"{}").status_code == 401
    monkeypatch.delenv("DOCUMENSO_WEBHOOK_SECRET")
    assert _hook("DOCUMENT_OPENED", "x").status_code == 503          # jamais accepté sans secret


def test_webhook_enveloppe_inconnue_ne_plante_pas():
    assert _hook("DOCUMENT_COMPLETED", "envelope_inconnue", extra="z").json().get("inconnu") is True


# ── isolation ────────────────────────────────────────────────────
def test_isolation_entre_tenants(monkeypatch):
    monkeypatch.setenv("SIGNATURE_API_KEYS", "cleA,cleB")
    r = client.post("/signatures/preparer", headers={"X-API-Key": "cleA"}, json={
        "titre": "Privé A", "signataires": SIG, "pdf_base64": _b64(_pdf(1, 777))})
    sid = r.json()["id"]
    assert client.get(f"/signatures/{sid}", headers={"X-API-Key": "cleB"}).status_code == 404
    assert client.get(f"/signatures/{sid}").status_code == 401


# ── adaptateur Documenso (forme des requêtes, sans réseau) ───────
def _documenso(handler):
    return fournisseurs.ProviderDocumenso("http://doc:3000", "api_secret", transport=httpx.MockTransport(handler))


def test_documenso_envoyer_cree_puis_distribue():
    vus = []

    def handler(req: httpx.Request):
        vus.append((req.method, req.url.path, req.headers.get("authorization")))
        if req.url.path == "/api/v2/envelope/create":
            assert b'"role": "SIGNER"' in req.content and b'"type": "SIGNATURE"' in req.content
            assert b"%PDF" in req.content and b"multipart/form-data" in req.headers["content-type"].encode()
            return httpx.Response(200, json={"id": "envelope_abc"})
        if req.url.path == "/api/v2/envelope/distribute":
            assert json.loads(req.content) == {"envelopeId": "envelope_abc"}
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)
    sig = {"titre": "T", "signataires": SIG, "nb_pages": 3}
    r = _documenso(handler).envoyer(sig, _pdf(3))
    assert r == {"id_externe": "envelope_abc", "reel": True, "message": "Envoyé aux signataires via Documenso."}
    assert [v[1] for v in vus] == ["/api/v2/envelope/create", "/api/v2/envelope/distribute"]
    assert all(v[2] == "api_secret" for v in vus)                    # jeton brut, sans « Bearer »


def test_documenso_erreur_http_remontee_sans_fuite():
    p = _documenso(lambda req: httpx.Response(401, json={"error": "token api_secret invalide"}))
    with pytest.raises(fournisseurs.ProviderErreur) as ex:
        p.envoyer({"titre": "T", "signataires": SIG, "nb_pages": 1}, _pdf())
    assert "api_secret" not in str(ex.value) and "401" in str(ex.value)


def test_documenso_statut_et_annulation():
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json={"status": "COMPLETED"})
        assert json.loads(req.content)["envelopeId"] == "e1"
        return httpx.Response(200, json={"success": True})
    p = _documenso(handler)
    assert p.statut("e1") == {"statut": "signed"}
    p.annuler("e1")


def test_documenso_telechargement_refuse_si_pas_signe_ou_format_inattendu():
    items = [{"id": "item_1"}]

    def handler_pas_fini(req):
        return httpx.Response(200, json={"status": "PENDING", "envelopeItems": items})
    with pytest.raises(fournisseurs.ProviderErreur):
        _documenso(handler_pas_fini).telecharger_signe("e1")

    def handler_bizarre(req):
        if req.url.path.endswith("/download"):
            return httpx.Response(200, json={"url": "https://x"})
        return httpx.Response(200, json={"status": "COMPLETED", "envelopeItems": items})
    with pytest.raises(fournisseurs.ProviderErreur) as ex:
        _documenso(handler_bizarre).telecharger_signe("e1")
    assert "non vérifié" in str(ex.value)

    pdf = _pdf()

    def handler_ok(req):
        if req.url.path == "/api/v2/envelope/item/item_1/download":
            return httpx.Response(200, content=pdf)
        return httpx.Response(200, json={"status": "COMPLETED", "envelopeItems": items})
    assert _documenso(handler_ok).telecharger_signe("e1") == pdf


def test_signe_archive_via_webhook_avec_prestataire_reel(monkeypatch):
    """Bout en bout (transport simulé) : envoi -> webhook COMPLETED -> PDF signé archivé + empreinte."""
    pdf_signe = _pdf(1, 31337)

    def handler(req):
        p = req.url.path
        if p == "/api/v2/envelope/create":
            return httpx.Response(200, json={"id": "envelope_e2e"})
        if p == "/api/v2/envelope/distribute":
            return httpx.Response(200, json={"success": True})
        if p.endswith("/download"):
            return httpx.Response(200, content=pdf_signe)
        return httpx.Response(200, json={"status": "COMPLETED", "envelopeItems": [{"id": "item_1"}]})
    prov = _documenso(handler)
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: prov)
    s = _prep("E2E")
    e = client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True}).json()
    assert e["reel"] is True and e["id_externe"] == "envelope_e2e"
    _hook("DOCUMENT_COMPLETED", "envelope_e2e", status="COMPLETED")
    meta = client.get(f"/signatures/{e['id']}/signe").json()
    assert meta["disponible"] is True and meta["empreinte_signe"] == domaine.empreinte(pdf_signe)
    assert client.get(f"/signatures/{e['id']}/signe.pdf").content == pdf_signe


def test_memoire_injoignable_ne_bloque_pas_l_envoi():
    s = _prep("Mémoire KO")           # MEMOIRE_URL pointe vers un port fermé (conftest)
    assert client.post(f"/signatures/{s['id']}/envoyer", json={"confirme": True}).status_code == 200


# ── contenu_markdown (rendu via la brique export) ────────────────
def _faux_export(monkeypatch, pdf=None, panne=False):
    appels = []
    contenu = pdf or _pdf(2, marque=7)

    def post(url, **kw):
        appels.append(("POST", url, kw.get("json")))
        if panne:
            raise httpx.ConnectError("export injoignable")
        return httpx.Response(200, json={"url": "/fichiers/x.pdf", "fichier": "x.pdf"},
                              request=httpx.Request("POST", url))

    def get(url, **kw):
        appels.append(("GET", url, None))
        return httpx.Response(200, content=contenu, request=httpx.Request("GET", url))

    monkeypatch.setattr(main.httpx, "post", post)
    monkeypatch.setattr(main.httpx, "get", get)
    return appels


def _prep_md(**kw):
    corps = {"titre": "Contrat MD", "signataires": SIG, "contenu_markdown": "# Contrat\n\nTexte."}
    corps.update(kw)
    return client.post("/signatures/preparer", json=corps)


def test_preparer_depuis_markdown_rend_le_pdf_via_export(monkeypatch):
    appels = _faux_export(monkeypatch)
    r = _prep_md()
    assert r.status_code == 200 and r.json()["statut"] == "pending_approval" and r.json()["nb_pages"] == 2
    assert appels[0][0] == "POST" and appels[0][1].endswith("/pdf")
    assert appels[0][2]["markdown"].startswith("# Contrat")
    assert client.get(r.json()["apercu_pdf"]).content.startswith(b"%PDF")


def test_markdown_est_idempotent_sur_le_texte_pas_sur_le_pdf(monkeypatch):
    _faux_export(monkeypatch, pdf=_pdf(1, marque=1))
    a = _prep_md().json()
    _faux_export(monkeypatch, pdf=_pdf(1, marque=2))      # rendu différent octet à octet
    b = _prep_md().json()
    assert a["id"] == b["id"] and b["deja_prepare"] is True


def test_exactement_une_source_de_document(monkeypatch):
    _faux_export(monkeypatch)
    assert _prep_md(contenu_markdown="").status_code == 422
    assert _prep_md(pdf_base64=_b64(_pdf())).status_code == 422


def test_export_injoignable_donne_502_propre(monkeypatch):
    _faux_export(monkeypatch, panne=True)
    r = _prep_md()
    assert r.status_code == 502 and "export" in r.text
