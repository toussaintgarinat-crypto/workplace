"""Accès internet : les ateliers sont servis sur un sous-domaine, pas sur un port."""
from urls_ui import url_brique


def test_hote_public_donne_un_sous_domaine(monkeypatch):
    monkeypatch.setenv("PUBLIC_HOST", "workplace.example.org")
    assert url_brique("TRANSCRIPTION", "https", "workplace.example.org") == "https://transcription.example.org/atelier"
    assert url_brique("AGENDA", "https", "workplace.example.org") == "https://agenda.example.org/app"
    # Non publiée (console d'administration) : comportement historique.
    assert url_brique("DEV_IDE", "https", "workplace.example.org") == "https://workplace.example.org:8744/"


def test_lan_inchange(monkeypatch):
    monkeypatch.setenv("PUBLIC_HOST", "workplace.example.org")
    assert url_brique("TRANSCRIPTION", "http", "192.168.1.89:5100") == "http://192.168.1.89:5980/atelier"
