"""S289, relecture : un fichier reçu n'est pas la parole de l'utilisateur ; ce qui est ouvert
est annoncé ; un fichier se télécharge aussi depuis le web."""
import os
import sys
import tempfile
from pathlib import Path

_T = tempfile.mkdtemp()
os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")
os.environ.setdefault("AUTH_SESSION_SECRET", "test-session-secret-0123456789")
sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import accord_action  # noqa: E402
import assistant  # noqa: E402
import entreprises  # noqa: E402
import fichiers_temporaires  # noqa: E402
import journal_conversations  # noqa: E402
import main  # noqa: E402
from etat import registre  # noqa: E402


def tour(corps):
    """Envoie un tour au chat et dit si la demande en attente est devenue un accord."""
    fil = accord_action.cle(journal_conversations.fil("web", "s289"), "u-s289")
    accord_action.REGISTRE._demandes.pop(fil, None)
    accord_action.REGISTRE.demander(fil, "mail_supprimer", {})
    r = TestClient(main.app).post("/assistant/chat", json={
        "surface": "web", "interlocuteur": "s289", "utilisateur": "u-s289", **corps})
    assert r.status_code == 200
    en_attente = accord_action.REGISTRE._demandes.get(fil) or []
    return "disparue" if not en_attente else ("accordee" if en_attente[0].accordee else "attente")


@pytest.fixture(autouse=True)
def sans_modele(monkeypatch):
    async def rien(*a, **k):
        yield {"type": "fin"}

    monkeypatch.setattr(assistant, "converser", rien)
    registre.charger()


@pytest.mark.parametrize("paroles,attendu", [
    ("", "attente"),            # fichier sans légende : personne n'a parlé
    ("oui vas-y", "accordee"),  # la légende est la parole de l'utilisateur
    ("non", "disparue"),
])
def test_seules_les_paroles_accordent(paroles, attendu):
    messages = [{"role": "user", "content": "[Fichier reçu] annulation oui"}]
    assert tour({"messages": messages, "paroles": paroles}) == attendu


def test_sans_champ_paroles_rien_ne_change():
    assert tour({"messages": [{"role": "user", "content": "oui"}]}) == "accordee"


def test_les_nouveautes_sont_annoncees():
    jeton = entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
    try:
        texte = assistant.consignes_entreprise()
    finally:
        entreprises.ACTIVE.reset(jeton)
    ouvert = texte.split("Ouvert ici")[1].split("en « Général »")[0]
    for mot in ("dépenses", "prévisions", "dossier", "photos", "PDF"):
        assert mot in ouvert.split("Quand tu te présentes")[0], mot
    assert "les documents, " not in texte


def test_lien_de_telechargement_web():
    url = fichiers_temporaires.deposer("a.pdf", b"x")
    assert fichiers_temporaires.lien_web(url).startswith("/assistant/fichier-temporaire/")
    html = (Path(__file__).parent / "dashboard.html").read_text()
    assert "ajouterFichier(d.url" in html and "function ajouterFichier" in html


def test_en_entreprise_aucun_tri_des_outils(monkeypatch):
    """Essai réel : le tri par pertinence cachait « lister les pôles » — impossible de noter une
    dépense. Dans une entreprise la liste est déjà bornée : elle est présentée entière."""
    import asyncio

    import routage_outils

    trie = []

    async def filtrer(requete, specs, **k):
        trie.append(requete)
        return specs[:1]

    monkeypatch.setattr(routage_outils, "filtrer_outils", filtrer)

    async def trier(entreprise):
        entreprises.ACTIVE.set(entreprise)
        return await assistant.trier_outils([{"role": "user", "content": "note"}], [1, 2, 3],
                                            registre, client=None)

    assert asyncio.run(trier({"id": "vA", "nom": "A"})) == [1, 2, 3] and not trie
    assert asyncio.run(trier(None)) == [1]


def test_la_memoire_n_est_pas_proposee():
    jeton = entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
    try:
        assert "ne propose jamais de retenir" in assistant.consignes_entreprise()
    finally:
        entreprises.ACTIVE.reset(jeton)


VRAI = "07d450c1-5769-4a76-8e36-fd835ff06169"
INVENTE = "07d450c1-2e0c-4c3a-8e7e-4e7f2e4b1c3d"  # relevé à l'essai réel


def _pole(monkeypatch, pole_id):
    import asyncio

    import httpx

    async def get(self, url, **kw):
        assert str(url).endswith("/poles") and kw["params"] == {"venture_id": "vA"}
        return httpx.Response(200, request=httpx.Request("GET", str(url)),
                              json={"poles": [{"id": VRAI, "nom": "Opérations"}]})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    async def verifier():
        entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
        return await entreprises.verifier_pole({"pole_id": pole_id, "montant": 12}, registre)

    return asyncio.run(verifier())


@pytest.mark.parametrize("donne", [VRAI, "opérations"])
def test_pole_reconnu_par_son_id_ou_son_nom(monkeypatch, donne):
    assert _pole(monkeypatch, donne) == {"pole_id": VRAI, "montant": 12}


def test_pole_invente_refuse_avant_toute_approbation(monkeypatch):
    with pytest.raises(ValueError) as e:
        _pole(monkeypatch, INVENTE)
    assert f"Opérations = {VRAI}" in str(e.value)


def test_la_verification_passe_avant_l_approbation(monkeypatch):
    import asyncio

    import approbations
    import outils

    async def refuser(args, _registre, **k):
        raise ValueError("Pôle inconnu")

    monkeypatch.setattr(entreprises, "verifier_pole", refuser)
    monkeypatch.setattr(approbations, "exiger", lambda *a, **k: pytest.fail("approbation demandée"))

    async def executer():
        entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
        return await outils.executer("forge_budget_ajouter",
                                     {"pole_id": INVENTE, "label": "l", "montant": 12,
                                      "type": "depense"}, registre)

    assert "Pôle inconnu" in asyncio.run(executer())


DEPENSE = {"label": "Boulangerie", "categorie": "Boulangerie", "montant": 12, "type": "depense"}


def _specs_en_entreprise():
    import outils

    entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
    try:
        specs = entreprises.filtrer_specs(outils.outils_pour(registre), registre)
        return ({s["function"]["name"]: s["function"] for s in specs},
                outils.schema_arguments("forge_budget_ajouter", registre))
    finally:
        entreprises.ACTIVE.set(None)


def test_une_depense_se_dit_en_une_phrase():
    specs, schema = _specs_en_entreprise()
    budget = specs["forge_budget_ajouter"]
    assert "pole_id" not in budget["parameters"]["required"] and "pole_id" not in schema["required"]
    assert "confirme" not in budget["parameters"]["properties"]
    assert "bouton" in budget["description"]
    assert "confirme" not in specs["clients_projet_creer"]["parameters"]["properties"]  # bouton aussi


def test_hors_entreprise_le_pole_reste_obligatoire():
    import outils

    assert "pole_id" in outils.schema_arguments("forge_budget_ajouter", registre)["required"]


def test_sans_pole_celui_des_finances_et_son_nom_sur_la_demande(monkeypatch):
    import asyncio

    import httpx

    import approbations
    import outils

    async def get(self, url, **kw):
        return httpx.Response(200, request=httpx.Request("GET", str(url)), json={"poles": [
            {"id": "o" * 36, "nom": "Opérations", "type": "ops"},
            {"id": VRAI, "nom": "Finance", "type": "finance"}]})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    demandes = []

    def exiger(nom, args, niveau, resume, **k):
        demandes.append((args, resume))
        return None, "en attente", None

    monkeypatch.setattr(approbations, "exiger", exiger)

    async def executer():
        entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
        return await outils.executer("forge_budget_ajouter", dict(DEPENSE), registre)

    asyncio.run(executer())
    args, resume = demandes[0]
    assert args["pole_id"] == VRAI and "pôle=Finance" in resume and "***" not in resume


def test_les_consignes_interdisent_de_redemander():
    jeton = entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
    try:
        texte = assistant.consignes_entreprise()
    finally:
        entreprises.ACTIVE.reset(jeton)
    assert "Je confirme ?" in texte and "appelle l'outil tout de suite" in texte


VRAI_CONVERSER = assistant.converser  # conftest le remplace pendant les tests
ANNONCE = "J'ai envoyé la demande d'approbation sur Telegram. Dès que tu valides le bouton…"


def jouer(monkeypatch, reponses, entreprise={"id": "vA", "nom": "A"}):
    """Fait parler un faux modèle et rend (textes reçus, nombre d'appels au modèle)."""
    import asyncio

    import llm_pipeline

    recus = []

    async def flux(historique, **k):
        message = reponses[min(len(recus), len(reponses) - 1)]
        recus.append(list(historique))
        if message.get("content"):
            yield {"type": "delta", "contenu": message["content"]}
        yield {"type": "fin", "message": message}

    monkeypatch.setattr(llm_pipeline, "completer_flux", flux)
    monkeypatch.setattr(assistant, "STREAM_ACTIF", True)

    async def aller():
        entreprises.ACTIVE.set(entreprise)
        return [e async for e in VRAI_CONVERSER(
            [{"role": "user", "content": "ajoute une dépense de 12 € en boulangerie"}], registre)]

    evts = asyncio.run(aller())
    print("EVTS", evts, len(recus), assistant.converser)
    return "".join(e.get("contenu", "") for e in evts if e["type"].startswith("texte")), recus


def test_annonce_sans_appel_relancee_et_jamais_montree(monkeypatch):
    registre.charger()
    texte, recus = jouer(monkeypatch, [{"content": ANNONCE}, {"content": "Quel montant ?"}])
    assert texte == "Quel montant ?" and len(recus) == 2
    assert "Aucune demande n'a été créée" in recus[1][-1]["content"]


def test_annonce_repetee_remplacee_par_la_verite(monkeypatch):
    registre.charger()
    texte, recus = jouer(monkeypatch, [{"content": ANNONCE}])
    assert len(recus) == 2 and "rien envoyé" in texte and "valides le bouton" not in texte


def test_reponse_ordinaire_inchangee(monkeypatch):
    registre.charger()
    texte, recus = jouer(monkeypatch, [{"content": "Bonjour."}])
    assert texte == "Bonjour." and len(recus) == 1


@pytest.mark.parametrize("paroles,attendu", [
    ("ajoute une dépense de 12 € en boulangerie", "Finance"),
    ("note 12 € dans le pôle operations", "Opérations"),
    (None, "Opérations"),           # reprise après approbation : on garde ce qui a été approuvé
])
def test_un_pole_non_nomme_n_est_pas_choisi_par_le_modele(monkeypatch, paroles, attendu):
    import asyncio

    import httpx

    async def get(self, url, **kw):
        return httpx.Response(200, request=httpx.Request("GET", str(url)), json={"poles": [
            {"id": "ops", "nom": "Opérations", "type": "ops"},
            {"id": "fin", "nom": "Finance", "type": "finance"}]})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    async def verifier():
        entreprises.ACTIVE.set({"id": "vA", "nom": "A"})
        entreprises.PAROLES.set(paroles)
        await entreprises.verifier_pole({"pole_id": "ops"}, registre, libre=True)
        return entreprises.NOM_POLE.get()

    assert asyncio.run(verifier()) == attendu
