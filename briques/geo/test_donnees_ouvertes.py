"""S251a — faisabilité d'un jumeau à partir de la base ouverte LiDAR HD (zéro réseau)."""
import csv
import io
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import donnees_ouvertes as do
import main

COLONNES = ["code_insee", "nom_commune", "code_departement", "population", "superficie_km2",
            "couverture_pct", "annee_acquisition_dominante", "date_acquisition_debut",
            "date_acquisition_fin", "nombre_dalles", "capteur_dominant",
            "classification_dominante", "densite_points_par_m2", "age_lidar_ans", "date_extraction"]


def ligne(**kw):
    base = dict.fromkeys(COLONNES, "")
    base.update(kw)
    return base


# Toulouse : valeurs RÉELLES lues le 2026-11-30 (data.gouv.fr, extraction 2026-09-06).
TOULOUSE = ligne(code_insee="31555", nom_commune="Toulouse", code_departement="31",
                 population="514819", superficie_km2="118.3", couverture_pct="100.0",
                 date_acquisition_debut="2022-05-29", date_acquisition_fin="2023-09-16",
                 nombre_dalles="159", capteur_dominant="RIEGL VQ-1560 II",
                 classification_dominante="IGN_AUTO_V5", densite_points_par_m2="28.5",
                 age_lidar_ans="4.2", date_extraction="2026-09-06")
# Les lignes suivantes sont SYNTHÉTIQUES (cas limites des règles), pas des communes réelles.
PARTIELLE = ligne(code_insee="99001", nom_commune="Partielleville", code_departement="99",
                  couverture_pct="62.0", nombre_dalles="10", densite_points_par_m2="25")
CLAIRSEMEE = ligne(code_insee="99002", nom_commune="Clairsemée", code_departement="99",
                   couverture_pct="100.0", nombre_dalles="10", densite_points_par_m2="4.5")
SANS_DALLE = ligne(code_insee="99003", nom_commune="Videville", code_departement="99",
                   couverture_pct="0.0", nombre_dalles="0")
VIEILLE = ligne(code_insee="99004", nom_commune="Anciennebourg", code_departement="99",
                couverture_pct="100.0", nombre_dalles="5", densite_points_par_m2="12",
                age_lidar_ans="6.1")
SM_A = ligne(code_insee="99005", nom_commune="Saint-Martin", code_departement="01",
             couverture_pct="100", nombre_dalles="3", densite_points_par_m2="20")
SM_B = ligne(code_insee="99006", nom_commune="Saint-Martin", code_departement="02",
             couverture_pct="100", nombre_dalles="3", densite_points_par_m2="20")
ACCENT = ligne(code_insee="99007", nom_commune="L'Étang-Salé", code_departement="97",
               couverture_pct="100", nombre_dalles="3", densite_points_par_m2="20")
COMMUNES = [TOULOUSE, PARTIELLE, CLAIRSEMEE, SANS_DALLE, VIEILLE, SM_A, SM_B, ACCENT]


def test_toulouse_est_possible_avec_les_vrais_chiffres():
    r = do.verifier("Toulouse", communes=COMMUNES)
    assert r["verdict"] == "oui"
    assert r["donnees"]["couverture_pct"] == 100.0 and r["donnees"]["nombre_dalles"] == 159
    assert r["donnees"]["densite_points_par_m2"] == 28.5
    assert r["donnees"]["date_vol_debut"] == "2022-05-29"
    assert "Licence Ouverte" in r["licence"] and r["source"].startswith("https://www.data.gouv.fr/")
    assert r["limites"], "les limites (pas de façades) doivent toujours être dites"


def test_couverture_insuffisante_donne_partiel():
    r = do.verifier("Partielleville", communes=COMMUNES)
    assert r["verdict"] == "partiel" and "62" in r["raison"]


def test_densite_insuffisante_donne_partiel():
    r = do.verifier("Clairsemée", communes=COMMUNES)
    assert r["verdict"] == "partiel" and "4.5" in r["raison"]


def test_aucune_dalle_donne_non():
    assert do.verifier("Videville", communes=COMMUNES)["verdict"] == "non"


def test_seuils_aux_bornes():
    assert do.verdict_ville(ligne(couverture_pct="95", nombre_dalles="1", densite_points_par_m2="10"))[0] == "oui"
    assert do.verdict_ville(ligne(couverture_pct="94.9", nombre_dalles="1", densite_points_par_m2="10"))[0] == "partiel"
    assert do.verdict_ville(ligne(couverture_pct="100", nombre_dalles="1", densite_points_par_m2="9.9"))[0] == "partiel"
    assert do.verdict_ville(ligne(couverture_pct="100", nombre_dalles="1", densite_points_par_m2=""))[0] == "partiel"


def test_homonymes_donnent_ambigu_sans_verdict():
    r = do.verifier("Saint-Martin", communes=COMMUNES)
    assert r["verdict"] == "ambigu" and len(r["candidates"]) == 2
    assert "donnees" not in r


def test_recherche_par_code_insee_et_sans_accent():
    assert do.verifier("31555", communes=COMMUNES)["donnees"]["commune"] == "Toulouse"
    assert do.verifier("etang sale", communes=COMMUNES)["donnees"]["commune"] == "L'Étang-Salé"
    assert do.verifier("TOULOUSE", communes=COMMUNES)["verdict"] == "oui"


def test_lieu_inconnu_est_non_verifiable_pas_non():
    r = do.verifier("Atlantide", communes=COMMUNES)
    assert r["verdict"] == "non_verifiable" and r["non_verifie"]


def test_type_hors_perimetre_est_non_verifiable():
    for t in ("objet", "piece", "musee"):
        r = do.verifier("Toulouse", t, communes=COMMUNES)
        assert r["verdict"] == "non_verifiable" and "vidéo" in r["raison"]


def test_donnees_anciennes_avertissent():
    r = do.verifier("Anciennebourg", communes=COMMUNES)
    assert r["verdict"] == "oui" and any("anciennes" in a for a in r["avertissements"])


# ── Réseau et cache : jamais de verdict inventé ────────────────────────────
class _ClientHS:
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get(self, *a, **k): raise httpx.ConnectError("réseau coupé")
    def stream(self, *a, **k): raise httpx.ConnectError("réseau coupé")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("GEO_OUVERT_CACHE", str(tmp_path))
    return tmp_path


def _ecrire_csv(chemin, lignes):
    tampon = io.StringIO()
    w = csv.DictWriter(tampon, fieldnames=COLONNES)
    w.writeheader()
    w.writerows(lignes)
    chemin.write_text(tampon.getvalue(), encoding="utf-8")


def test_reseau_coupe_sans_cache_est_non_verifiable(cache, monkeypatch):
    monkeypatch.setattr(do.httpx, "Client", _ClientHS)
    r = do.verifier("Toulouse")
    assert r["verdict"] == "non_verifiable" and "Impossible" in r["raison"]


def test_reseau_coupe_avec_cache_perime_repond_en_le_disant(cache, monkeypatch):
    fichier = cache / "lidar_hd_par_commune.csv"
    _ecrire_csv(fichier, [TOULOUSE])
    vieux = time.time() - 30 * 24 * 3600
    os.utime(fichier, (vieux, vieux))
    monkeypatch.setattr(do.httpx, "Client", _ClientHS)
    r = do.verifier("Toulouse")
    assert r["verdict"] == "oui" and any("périmées" in a for a in r["avertissements"])


def test_cache_frais_ne_touche_pas_au_reseau(cache, monkeypatch):
    _ecrire_csv(cache / "lidar_hd_par_commune.csv", [TOULOUSE])
    monkeypatch.setattr(do.httpx, "Client", _ClientHS)   # exploserait si appelé
    assert do.verifier("Toulouse")["verdict"] == "oui"


def test_route_http_et_manifeste(cache, monkeypatch):
    _ecrire_csv(cache / "lidar_hd_par_commune.csv", [TOULOUSE])
    monkeypatch.setattr(do.httpx, "Client", _ClientHS)
    client = TestClient(main.app)
    r = client.get("/donnees-ouvertes/verifier", params={"lieu": "Toulouse"})
    assert r.status_code == 200 and r.json()["verdict"] == "oui"
    assert client.get("/donnees-ouvertes/verifier", params={"lieu": "T"}).status_code == 422
    import json
    manifeste = json.load(open(os.path.join(os.path.dirname(__file__), "manifest.json"), encoding="utf-8"))
    cap = next(c for c in manifeste["capacites"] if c["nom"] == "donnees_ouvertes_verifier")
    assert cap["chemin"] == "/donnees-ouvertes/verifier" and cap["methode"] == "GET" and cap["action"] is False
    assert manifeste["version"] == main.VERSION
