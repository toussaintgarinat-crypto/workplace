"""S287 — vue cadrée sur l'adresse d'une entreprise (`X-Adresse`) et envoi depuis elle."""
import pytest
from fastapi.testclient import TestClient

import envoi
import fournisseurs
import main
import stockage

client = TestClient(main.app)
PRO = "contact@yourownpro.com"
H = {"X-API-Key": "k-ent"}
CADRE = {**H, "X-Adresse": PRO}


@pytest.fixture(autouse=True)
def monde(monkeypatch):
    monkeypatch.setattr(main, "_assurer_cache", lambda tenant: None)
    monkeypatch.setenv("MAIL_ADRESSES_PRO", PRO)
    tenant = main.tenant_actuel("k-ent", None, None)
    base = {"compte": "moi@gmail.com", "compte_id": "c1", "sujet": "S", "corps": "C"}
    stockage.remplacer_messages(tenant, [
        {**base, "id": "1", "de": "client@x.fr", "destinataires": PRO, "message_id": "<a@x>"},
        {**base, "id": "2", "de": "amie@x.fr", "destinataires": "moi@gmail.com"},
        {**base, "id": "3", "de": "pirate@x.fr", "destinataires": "xcontact@yourownpro.com contact@yourownpro.com.evil"},
    ])
    ids = {m["de"]: m["id"] for m in stockage.lister_messages(tenant)}
    partis = []
    monkeypatch.setattr(envoi, "envoyer_identite", lambda **kw: partis.append(kw))
    return {"pro": ids["client@x.fr"], "perso": ids["amie@x.fr"], "partis": partis, "tenant": tenant}


def test_liste_et_lecture_cadrees(monde):
    r = client.get("/mail", headers=CADRE).json()
    assert [m["de"] for m in r["messages"]] == ["client@x.fr"]
    assert client.get(f"/mail/{monde['pro']}", headers=CADRE).status_code == 200
    assert client.get(f"/mail/{monde['perso']}", headers=CADRE).status_code == 404
    assert len(client.get("/mail", headers=H).json()["messages"]) == 3


@pytest.mark.parametrize("methode,chemin,corps", [
    ("post", "/mail/{id}/lu", {}), ("post", "/mail/{id}/deplacer", {"dossier": "A"}),
    ("delete", "/mail/{id}", None), ("post", "/mail/brouillon", {"message_id": "{id}"}),
])
def test_actions_refusees_sur_un_mail_personnel(monde, methode, chemin, corps):
    if corps and "message_id" in corps:
        corps = {"message_id": monde["perso"]}
    kw = {"headers": CADRE, **({"json": corps} if corps is not None else {})}
    r = client.request(methode, chemin.replace("{id}", monde["perso"]), **kw)
    assert r.status_code == 404
    lot = client.post("/mail/supprimer-lot", json={"message_ids": [monde["perso"]]}, headers=CADRE)
    assert lot.json()["supprimes"] == 0


@pytest.mark.parametrize("methode,chemin", [
    ("post", "/comptes"), ("delete", "/comptes/c1"), ("post", "/filtres"), ("post", "/mail/envoyer"),
    ("post", "/demarchage/preparer"), ("get", "/demarchage/registre"),
])
def test_tout_le_reste_est_ferme(methode, chemin):
    assert client.request(methode, chemin, headers=CADRE, json={}).status_code == 403


def test_adresse_non_configuree_refusee():
    assert client.get("/mail", headers={**H, "X-Adresse": "moi@gmail.com"}).status_code == 403


def test_comptes_ne_montrent_que_l_adresse_pro():
    assert [c["adresse"] for c in client.get("/comptes", headers=CADRE).json()["comptes"]] == [PRO]
    assert client.get("/filtres", headers=CADRE).json() == {"filtres": []}


@pytest.mark.parametrize("entetes", [CADRE, H])
def test_reponse_part_de_l_adresse_pro_avec_le_fil(monde, entetes):
    br = client.post("/mail/brouillon", json={"message_id": monde["pro"]}, headers=entetes).json()["brouillon"]
    r = client.post(f"/brouillons/{br['id']}/envoyer", json={}, headers=entetes).json()
    assert r["de"] == PRO and r["mode"] == "reel"
    assert monde["partis"][0]["de"] == PRO and monde["partis"][0]["ref"] == "<a@x>"


def test_message_neuf_part_de_l_adresse_pro(monde):
    br = client.post("/mail/composer", json={"a": "c@x.fr", "dictee": "bonjour"}, headers=CADRE).json()["brouillon"]
    client.post(f"/brouillons/{br['id']}/envoyer", json={}, headers=CADRE)
    assert monde["partis"][0]["de"] == PRO


def test_brouillon_personnel_invisible_et_inenvoyable(monde):
    br = client.post("/mail/brouillon", json={"message_id": monde["perso"]}, headers=H).json()["brouillon"]
    assert br["id"] not in [b["id"] for b in client.get("/brouillons", headers=CADRE).json()["brouillons"]]
    assert client.post(f"/brouillons/{br['id']}/envoyer", json={}, headers=CADRE).status_code == 404


def test_sans_cle_resend_erreur_et_brouillon_conserve(monde, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(main, "_assurer_cache", lambda tenant: None)
    monkeypatch.setenv("MAIL_ADRESSES_PRO", PRO)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    br = client.post("/mail/composer", json={"a": "c@x.fr", "dictee": "bonjour"}, headers=CADRE).json()["brouillon"]
    r = client.post(f"/brouillons/{br['id']}/envoyer", json={}, headers=CADRE)
    assert r.status_code == 502 and "RESEND_API_KEY" in r.text
    assert stockage.lire_brouillon(monde["tenant"], br["id"])["statut"] == "brouillon"


def test_smtp_resend(monkeypatch):
    vus = []

    class Faux:
        def __init__(self, host, port, timeout=0): vus.append((host, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): vus.append((u, p))
        def send_message(self, m): vus.append((m["From"], m["To"], m["In-Reply-To"]))

    monkeypatch.undo()
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setattr(envoi.smtplib, "SMTP_SSL", Faux)
    envoi.envoyer_identite(de=PRO, a="c@x.fr", sujet="S", corps="C", ref="<a@x>")
    assert vus == [("smtp.resend.com", 465), ("resend", "re_test"), (PRO, "c@x.fr", "<a@x>")]


def test_synchro_cherche_l_adresse_pro_au_dela_des_recents(monkeypatch):
    brut = (b"From: c@x.fr\r\nTo: =?utf-8?q?YOP?= <Contact@YourOwnPro.com>\r\nCc: d@x.fr\r\n"
            b"Message-ID: <z@x>\r\nSubject: s\r\n\r\ncorps")

    class Faux:
        def select(self, *a, **k): return "OK", []
        def logout(self): pass
        def uid(self, cmd, *args):
            if cmd == "search":
                return "OK", [b"5" if "TO" in args else b" ".join(str(i).encode() for i in range(10, 70))]
            return "OK", [(b"x FLAGS ()", brut)]

    imap = fournisseurs.Imap({"host": "h", "utilisateur": "u", "mot_de_passe": "p"})
    monkeypatch.setattr(imap, "_connecter", lambda: Faux())
    msgs = imap.recuperer(adresses=[PRO])
    assert len(msgs) == 51 and "5" in [m["id"] for m in msgs]
    assert msgs[0]["destinataires"] == f"{PRO} d@x.fr" and msgs[0]["message_id"] == "<z@x>"


def test_message_tape_a_la_main_part_tel_quel(monde, monkeypatch):
    async def interdit(*a, **k):
        raise AssertionError("aucune réécriture pour un texte tapé à la main")

    monkeypatch.setattr(main.resume, "rediger_nouveau", interdit)
    r = client.post("/mail/composer", headers=CADRE, json={
        "a": "c@x.fr", "sujet": "Objet exact", "dictee": "Bonjour,\n\n  mon texte.", "tel_quel": True})
    br = r.json()["brouillon"]
    assert (br["sujet"], br["corps"]) == ("Objet exact", "Bonjour,\n\n  mon texte.")
    client.post(f"/brouillons/{br['id']}/envoyer", json={}, headers=CADRE)
    assert monde["partis"][0]["de"] == PRO and monde["partis"][0]["corps"] == br["corps"]


def test_la_page_a_un_bouton_nouveau_mail():
    page = client.get("/").text
    assert "Nouveau mail" in page and "id=mNouveau" in page and "tel_quel:true" in page


def test_supprimer_un_brouillon_reste_cadre(monde):
    perso = client.post("/mail/brouillon", json={"message_id": monde["perso"]}, headers=H).json()["brouillon"]
    pro = client.post("/mail/brouillon", json={"message_id": monde["pro"]}, headers=H).json()["brouillon"]
    assert client.delete(f"/brouillons/{perso['id']}", headers=CADRE).status_code == 404
    assert client.delete(f"/brouillons/{pro['id']}", headers=CADRE).status_code == 200
    restants = [b["id"] for b in client.get("/brouillons", headers=H).json()["brouillons"]]
    assert perso["id"] in restants and pro["id"] not in restants


def test_un_brouillon_envoye_ne_se_supprime_pas(monde):
    br = client.post("/mail/brouillon", json={"message_id": monde["pro"]}, headers=H).json()["brouillon"]
    client.post(f"/brouillons/{br['id']}/envoyer", json={}, headers=H)
    assert client.delete(f"/brouillons/{br['id']}", headers=H).status_code == 404


def test_la_page_liste_les_brouillons():
    page = client.get("/").text
    assert "id=mBrouillons" in page and "API+'/brouillons'" in page
