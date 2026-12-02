"""Tests offline : machine d'états, idempotence, garde-fous d'envoi, webhook, mémoire best-effort."""
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import domaine
import fournisseurs
import main
import pdf as pdf_mod
import stockage

PDF = b"%PDF-1.4 faux pdf de test"


@pytest.fixture(autouse=True)
def pdf_mock(monkeypatch):
    monkeypatch.setattr(pdf_mod, "_rendu", lambda html: (PDF, 1))   # pas de WeasyPrint en test
    monkeypatch.delenv("COURRIER_API_KEYS", raising=False)


client = TestClient(main.app)

ADR = {"nom": "Jean Dupont", "ligne1": "1 rue de la Paix", "code_postal": "75002", "ville": "Paris"}
DEST = {"nom": "Société X", "ligne1": "10 avenue Foch", "code_postal": "31000", "ville": "Toulouse"}


def _corps(objet="Mise en demeure", corps="Bonjour.\n\nVeuillez payer.", ref="D-1"):
    return {"expediteur": dict(ADR), "destinataire": dict(DEST), "objet": objet, "corps": corps,
            "reference_dossier": ref}


def _prepare(**kw):
    r = client.post("/courriers/preparer", json=_corps(**kw))
    assert r.status_code == 200, r.text
    return r.json()


# ── domaine ──────────────────────────────────────────────────────
def test_transitions_strictes():
    assert domaine.transition_permise("draft", "pending_approval")
    assert not domaine.transition_permise("draft", "sending")        # pas de raccourci
    assert not domaine.transition_permise("sent", "sending")
    assert not domaine.transition_permise("failed", "sending")
    with pytest.raises(domaine.TransitionInterdite):
        domaine.verifier_transition("pending_approval", "sent")


def test_transitions_postales():
    assert domaine.transition_postale_permise(None, "printed")
    assert domaine.transition_postale_permise("printed", "in_transit")
    assert not domaine.transition_postale_permise("delivered", "in_transit")


def test_adresse_invalide():
    assert "code postal invalide (5 chiffres)" in domaine.valider_adresse({**ADR, "code_postal": "75"})
    assert domaine.valider_adresse(ADR) == []


# ── préparation ──────────────────────────────────────────────────
def test_preparer_met_en_attente_d_approbation_sans_envoyer():
    c = _prepare(objet="Prep 1")
    assert c["statut"] == "pending_approval"
    assert c["reel"] is False and c["mode"] == "dry_run"
    assert c["cout_estime_cents"] > 0
    assert client.get(c["apercu_pdf"]).content == PDF


def test_preparer_adresse_invalide_422():
    b = _corps()
    b["destinataire"]["code_postal"] = "abc"
    r = client.post("/courriers/preparer", json=b)
    assert r.status_code == 422


def test_preparer_est_idempotent():
    a = _prepare(objet="Idem")
    b = _prepare(objet="Idem")
    assert a["id"] == b["id"] and b["deja_prepare"] is True


# ── garde-fous d'envoi ───────────────────────────────────────────
def test_envoi_refuse_sans_confirmation():
    c = _prepare(objet="Sans confirme")
    r = client.post(f"/courriers/{c['id']}/envoyer", json={})
    assert r.status_code == 403
    assert client.get(f"/courriers/{c['id']}").json()["statut"] == "pending_approval"


def test_envoi_simule_puis_idempotent():
    c = _prepare(objet="Envoi")
    r = client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True})
    assert r.status_code == 200 and r.json()["statut"] == "sent"
    assert r.json()["reel"] is False and r.json()["id_prestataire"].startswith("sim-")
    r2 = client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True})
    assert r2.json()["deja_envoye"] is True
    assert r2.json()["id_prestataire"] == r.json()["id_prestataire"]   # pas de 2e envoi


def test_un_seul_envoi_chez_le_prestataire(monkeypatch):
    appels = []
    base = fournisseurs.ProviderSimule()
    orig = base.send_letter
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: type(
        "P", (fournisseurs.ProviderSimule,),
        {"send_letter": lambda s, c, p, k: (appels.append(1), orig(c, p, k))[1]})())
    c = _prepare(objet="Compte appels")
    for _ in range(3):
        client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True})
    assert len(appels) == 1


def test_plafond_de_cout(monkeypatch):
    monkeypatch.setenv("COURRIER_PLAFOND_CENTS", "100")
    c = _prepare(objet="Cher")
    r = client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True})
    assert r.status_code == 422


def test_contenu_altere_apres_apercu_refuse(monkeypatch):
    import archive
    c = _prepare(objet="Altéré")
    ligne = stockage.lire("public", c["id"])
    archive.deposer(c["id"], "courrier", b"%PDF-autre contenu")
    r = client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True})
    assert r.status_code == 409
    assert ligne["statut"] == "pending_approval"


def test_echec_fournisseur_passe_en_failed(monkeypatch):
    class Casse(fournisseurs.ProviderSimule):
        def send_letter(self, *a):
            raise RuntimeError("panne prestataire")
    monkeypatch.setattr(fournisseurs, "fournisseur", lambda: Casse())
    c = _prepare(objet="Panne")
    r = client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True})
    assert r.status_code == 502
    assert client.get(f"/courriers/{c['id']}").json()["statut"] == "failed"


def test_mode_prod_sans_adaptateur_echoue_franchement(monkeypatch):
    monkeypatch.setenv("COURRIER_MODE", "prod")
    monkeypatch.setenv("LAPOSTE_API_KEY", "k")
    assert fournisseurs.fournisseur().nom == "laposte"
    c = _prepare(objet="Prod")
    r = client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True})
    assert r.status_code == 502                     # NotImplementedError, rien d'envoyé
    assert client.get(f"/courriers/{c['id']}").json()["statut"] == "failed"


def test_prod_exige_la_cle(monkeypatch):
    monkeypatch.setenv("COURRIER_MODE", "prod")
    monkeypatch.delenv("LAPOSTE_API_KEY", raising=False)
    assert fournisseurs.fournisseur().nom == "simule"   # jamais de réel sans clé


# ── webhook ──────────────────────────────────────────────────────
def _hook(payload, secret="secret-test"):
    corps = json.dumps(payload).encode()
    sig = hmac.new(secret.encode(), corps, hashlib.sha256).hexdigest()
    return client.post("/webhook/laposte", content=corps, headers={"X-Signature": sig})


def test_webhook_suivi_postal_et_dedup():
    c = _prepare(objet="Suivi")
    envoye = client.post(f"/courriers/{c['id']}/envoyer", json={"confirme": True}).json()
    p = {"event_id": "e1", "id_prestataire": envoye["id_prestataire"], "statut_postal": "printed"}
    assert _hook(p).status_code == 200
    assert _hook(p).json().get("doublon") is True                       # rejeu ignoré
    _hook({**p, "event_id": "e2", "statut_postal": "delivered"})
    assert client.get(f"/courriers/{c['id']}").json()["statut_postal"] == "delivered"
    _hook({**p, "event_id": "e3", "statut_postal": "in_transit"})       # régression refusée
    assert client.get(f"/courriers/{c['id']}").json()["statut_postal"] == "delivered"


def test_webhook_signature_invalide_400():
    r = client.post("/webhook/laposte", content=b"{}", headers={"X-Signature": "faux"})
    assert r.status_code == 400


def test_webhook_sans_secret_503(monkeypatch):
    monkeypatch.delenv("COURRIER_WEBHOOK_SECRET")
    assert client.post("/webhook/laposte", content=b"{}").status_code == 503


# ── isolation / preuves ──────────────────────────────────────────
def test_isolation_entre_tenants(monkeypatch):
    monkeypatch.setenv("COURRIER_API_KEYS", "cleA,cleB")
    r = client.post("/courriers/preparer", json=_corps(objet="Privé A"), headers={"X-API-Key": "cleA"})
    cid = r.json()["id"]
    assert client.get(f"/courriers/{cid}", headers={"X-API-Key": "cleB"}).status_code == 404
    assert client.get(f"/courriers/{cid}").status_code == 401


def test_preuve_rattachee():
    c = _prepare(objet="Preuves")
    r = client.post(f"/courriers/{c['id']}/preuves/scan_ar", content=PDF)
    assert r.status_code == 200
    assert client.post(f"/courriers/{c['id']}/preuves/scan_ar", content=b"pas pdf").status_code == 422
    assert client.post(f"/courriers/{c['id']}/preuves/autre", content=PDF).status_code == 422
