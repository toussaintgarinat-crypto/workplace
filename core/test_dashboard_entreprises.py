"""S287 — la barre d'entreprises de l'assistant (gabarit ; le comportement se vérifie au navigateur)."""
import os
import re
from pathlib import Path

PAGE = (Path(os.path.dirname(__file__)) / "dashboard.html").read_text(encoding="utf-8")


def _fonction(nom):
    debut = re.search(r"(async )?function %s\(" % nom, PAGE).start()
    suite = re.search(r"\n(async )?function |\nlet |\nconst ", PAGE[debut + 10:])
    return PAGE[debut:debut + 10 + suite.start()]


def test_barre_entreprises_presente():
    assert 'id="asst-entreprises"' in PAGE and 'id="asst-ent-agenda"' in PAGE
    for mode in ("occupe", "detail", "rien"):
        assert f'value="{mode}"' in PAGE


def test_chat_et_liste_envoient_l_entreprise():
    assert "_chatBody.entreprise = CONV_ENTREPRISE.id" in _fonction("envoyerMessage")
    assert "entreprise=" in _fonction("chargerConversations")
    assert PAGE.count("fetch('/assistant/chat'") == 1, "un seul chemin vers le chat"


def test_refus_du_serveur_affiche():
    assert "!r.ok" in _fonction("envoyerMessage")


def test_noms_sans_innerHTML():
    for nom in ("rendreEntreprises", "majModeEntreprise"):
        corps = _fonction(nom)
        assert "innerHTML" not in corps.replace("innerHTML = ''", "")


def test_ferme_en_entreprise_depot_et_voix_unmute():
    assert "CONV_ENTREPRISE" in _fonction("deposerFichier")
    assert "unmute" in _fonction("basculerMicro") and "CONV_ENTREPRISE" in _fonction("basculerMicro")


def test_dossiers_generaux_masques_en_entreprise():
    assert "'panel-dossiers'" in _fonction("majModeEntreprise")
