"""S287 — une conversation appartient à une entreprise, fixée à son premier message."""
import os
import sys
import tempfile

_T = tempfile.mkdtemp()
os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")
os.environ.setdefault("AUTH_SESSION_SECRET", "test-session-secret-0123456789")
sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import assistant  # noqa: E402
import auth  # noqa: E402
import entreprises  # noqa: E402
import journal_conversations as journal  # noqa: E402
import main  # noqa: E402
import outils_communs  # noqa: E402

http = TestClient(main.app)


@pytest.fixture(autouse=True)
def monde(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "CHEMIN", tmp_path / "journal.jsonl")
    monkeypatch.setattr(journal, "META", tmp_path / "meta.json")
    monkeypatch.setattr(entreprises, "CHEMIN", tmp_path / "entreprises.json")
    vus = []

    async def lister(registre):
        return [{"id": "vA", "nom": "A", "agenda": "occupe"}, {"id": "vB", "nom": "B", "agenda": "occupe"}]

    async def converser(messages, registre, **kw):
        vus.append({"entreprise": entreprises.ACTIVE.get(), "projet": kw.get("instructions_projet"),
                    "entetes": outils_communs.entetes_forge_sortants()})
        yield {"type": "texte", "contenu": "ok"}
        yield {"type": "fin"}

    monkeypatch.setattr(entreprises, "lister", lister)
    monkeypatch.setattr(assistant, "converser", converser)
    return vus


def dire(conv, entreprise=None, **extra):
    corps = {"messages": [{"role": "user", "content": "salut"}], "interlocuteur": conv, **extra}
    if entreprise:
        corps["entreprise"] = entreprise
    return http.post("/assistant/chat", json=corps)


def test_entreprise_fixee_au_premier_message(monde):
    assert dire("c1", "vA").status_code == 200
    assert journal.meta("web:c1")["venture_id"] == "vA"
    assert journal.meta("web:c1")["venture_nom"] == "A"
    assert monde[-1]["entreprise"] == {"id": "vA", "nom": "A"}


def test_entete_x_entreprise(monde):
    dire("c1", "vA")
    assert monde[-1]["entetes"]["X-Entreprise"] == "vA"
    dire("c2")
    assert "X-Entreprise" not in monde[-1]["entetes"]


def test_fil_garde_son_entreprise_si_corps_muet(monde):
    dire("c1", "vA")
    dire("c1")
    assert monde[-1]["entreprise"]["id"] == "vA"
    assert entreprises.ACTIVE.get() is None


def test_changement_409(monde):
    dire("c1", "vA")
    assert dire("c1", "vB").status_code == 409
    assert journal.meta("web:c1")["venture_id"] == "vA"


def test_general_non_vide_409(monde):
    dire("g1")
    assert dire("g1", "vA").status_code == 409
    assert "venture_id" not in journal.meta("web:g1")


def test_entreprise_inconnue_409_et_forge_injoignable_503(monde, monkeypatch):
    assert dire("c9", "vZ").status_code == 409

    async def panne(registre):
        raise entreprises.Indisponible("Forge injoignable")

    monkeypatch.setattr(entreprises, "lister", panne)
    assert dire("c8", "vA").status_code == 503
    assert monde == []


def test_projet_ignore_dans_une_entreprise(monde, monkeypatch):
    import projets
    monkeypatch.setattr(projets, "contexte_de", lambda pid: "SECRET PROJET" if pid else "")
    dire("c1", "vA", projet_id="p1", cible="mail")
    assert not monde[-1]["projet"]


def test_liste_separee_par_entreprise(monde):
    dire("g1"); dire("a1", "vA"); dire("b1", "vB")
    fils = lambda q: {f["fil"] for f in http.get("/assistant/conversations" + q).json()["fils"]}
    assert fils("") == {"web:g1"}
    assert fils("?entreprise=vA") == {"web:a1"}
    assert fils("?entreprise=vB") == {"web:b1"}


def test_historique_croise_exclut_les_entreprises(monde):
    dire("g1", utilisateur="u1")
    dire("a1", "vA", utilisateur="u1", messages=[{"role": "user", "content": "secret de A"}])
    contenus = [m["content"] for m in journal.messages_utilisateur("u1")]
    assert "salut" in contenus and "secret de A" not in contenus


def test_patch_conversation_ne_change_pas_l_entreprise(monde):
    dire("a1", "vA")
    http.patch("/assistant/conversations/web:a1", json={"venture_id": "vB", "titre": "x"})
    assert journal.meta("web:a1")["venture_id"] == "vA"


def test_reglage_agenda(monde):
    assert entreprises.reglage("vA")["agenda"] == "occupe"
    assert http.patch("/assistant/entreprises/vA", json={"agenda": "detail"}).status_code == 200
    assert entreprises.reglage("vA")["agenda"] == "detail"
    assert http.patch("/assistant/entreprises/vA", json={"agenda": "tout"}).status_code == 400
    assert http.patch("/assistant/entreprises/vZ", json={"agenda": "rien"}).status_code == 404
    assert http.get("/assistant/entreprises").json()["entreprises"][0]["id"] == "vA"


def test_reglage_sans_session_401(monde, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    assert http.patch("/assistant/entreprises/vA", json={"agenda": "rien"}).status_code == 401
    assert http.get("/assistant/entreprises").status_code == 401
