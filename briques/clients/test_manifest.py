"""Tout ce que la page de gestion sait faire, l'assistant de l'entreprise doit savoir le faire."""
import json
from pathlib import Path

import main

CAPACITES = json.loads((Path(__file__).parent / "manifest.json").read_text())["capacites"]


def test_chaque_action_de_gestion_a_sa_capacite():
    routes = {(m, r.path.replace("{projet_id}", "{id}"))
              for r in main.app.routes for m in getattr(r, "methods", ()) if m in ("POST", "DELETE")
              and not r.path.startswith("/evenements")}  # S289 : plomberie du Cœur
    declarees = {(c["methode"], c["chemin"]) for c in CAPACITES}
    assert routes - declarees == set()


def test_une_action_est_declaree_comme_telle_et_rattachee_a_l_entreprise():
    for c in CAPACITES:
        assert c["entreprise"] == "venture_id", c["nom"]
        assert c["action"] is (c["methode"] != "GET"), c["nom"]


def test_argent_et_envois_au_client_demandent_une_approbation():
    par_nom = {c["nom"]: c for c in CAPACITES}
    for nom in ("clients_paiement_recu", "clients_prelever", "clients_renvoyer_facture",
                "clients_demander_paiement", "clients_lien_generer"):
        assert par_nom[nom]["sensibilite"] == "donnees", nom
    assert par_nom["clients_projet_supprimer"]["sensibilite"] == "destructif"
