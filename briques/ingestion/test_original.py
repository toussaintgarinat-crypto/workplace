"""S289 — le fichier d'origine est gardé : on doit pouvoir le renvoyer tel quel."""
import pytest
from fastapi.testclient import TestClient

import stockage

OCTETS = b"Ticket du 26 : 12,50\x00\xff"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(stockage, "DB_CHEMIN", tmp_path / "ingestion.db")
    from main import app
    with TestClient(app) as c:
        yield c


def deposer(client):
    return client.post("/ingerer", files={"fichier": ("ticket.txt", OCTETS, "text/plain")},
                       data={"venture_id": "vA"}).json()["id"]


def test_relu_a_l_identique(client):
    doc = deposer(client)
    r = client.get(f"/documents/{doc}/fichier")
    assert r.content == OCTETS and r.headers["content-type"].startswith("text/plain")
    assert client.get(f"/documents/{doc}").json()["venture_id"] == "vA"


def test_supprime_avec_le_document(client, tmp_path):
    doc = deposer(client)
    client.delete(f"/documents/{doc}")
    assert not list((tmp_path / "originaux").iterdir())


def test_document_sans_original(client):
    doc = stockage.sauvegarder(nom="vieux", source="upload", type_mime=None, taille=1, texte="x")
    assert client.get(f"/documents/{doc}/fichier").status_code == 404
    assert client.get("/documents/inconnu/fichier").status_code == 404


def test_identifiant_importe_piege(client, tmp_path):
    (tmp_path / "secret").write_text("s")
    stockage.importer({"id": "../secret", "nom": "n", "texte_extrait": "t"})
    assert stockage.chemin_original("../secret") is None


def test_type_inconnu_devine_par_le_nom(monkeypatch):
    """Une photo annoncée « octet-stream » doit quand même être lue par l'OCR."""
    import extraction
    vus = []
    monkeypatch.setattr(extraction, "_extraire_image_ocr", lambda c: vus.append(c) or "TOTAL")
    texte = extraction.extraire_texte(b"\xff\xd8\xff", "photo-7.jpg", "application/octet-stream")
    assert "JFIF" not in texte and vus
