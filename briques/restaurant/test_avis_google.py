"""S282 — lien d'avis Google : validation pure, config cloisonnée, lien proposé à TOUTES les notes."""
import uuid

from fastapi.testclient import TestClient

import avis_domaine as ad
import main

client = TestClient(main.app)


def _resto():
    r = client.post("/auth/inscription", json={
        "email": f"ag-{uuid.uuid4().hex[:8]}@exemple.fr", "mot_de_passe": "motdepasse1",
        "nom_restaurant": "Chez Google"}).json()
    return {"Authorization": f"Bearer {r['session']}"}, r["restaurant"]["id"]


def test_url_valide_google_seulement():
    assert ad.url_avis_valide("https://g.page/r/abc/review")
    assert ad.url_avis_valide("https://www.google.com/maps/place/x")
    assert ad.url_avis_valide("https://maps.app.goo.gl/xyz")
    for mauvais in ("http://g.page/r/a", "https://evil.com/g.page", "https://google.com.evil.com/a",
                    "https://user:p@google.com/a", "javascript:alert(1)", "", None, 5, "https://" + "a" * 600 + ".google.com"):
        assert ad.url_avis_valide(mauvais) == ""


def test_config_et_lien_pour_toutes_les_notes():
    h, resto = _resto()
    code = client.post(f"/restaurants/{resto}/tables", headers=h, json={"numero": "1"}).json()["code"]
    # sans lien : aucun lien proposé
    r = client.post(f"/t/{code}/avis", json={"convive": "A", "note": 5}).json()
    assert r["lien_google"] is None
    assert client.patch(f"/restaurants/{resto}/avis/config", headers=h, json={"url": "https://evil.com/x"}).status_code == 400
    ok = client.patch(f"/restaurants/{resto}/avis/config", headers=h, json={"url": "https://g.page/r/abc/review"})
    assert ok.json()["config"]["url"] == "https://g.page/r/abc/review"
    # branche bonne note ET branche mauvaise note : le même lien, + retour privé enregistré
    for convive, note in (("B", 5), ("C", 1)):
        r = client.post(f"/t/{code}/avis", json={"convive": convive, "note": note, "commentaire": "x"}).json()
        assert r["lien_google"] == "https://g.page/r/abc/review" and r["retour_prive"] is True
    assert client.get(f"/restaurants/{resto}/avis", headers=h).json()["nombre"] == 3
    # vider désactive
    client.patch(f"/restaurants/{resto}/avis/config", headers=h, json={"url": ""})
    assert client.get(f"/restaurants/{resto}/avis/config", headers=h).json()["config"]["url"] == ""


def test_config_cloisonnee():
    h1, r1 = _resto()
    h2, _ = _resto()
    assert client.get(f"/restaurants/{r1}/avis/config", headers=h2).status_code in (403, 404)
    assert client.patch(f"/restaurants/{r1}/avis/config", headers=h2, json={"url": "https://g.page/a"}).status_code in (403, 404)
