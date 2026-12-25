"""S287 — porte fermée de l'adaptateur.

Quand le Cœur travaille « dans une entreprise », il envoie `X-Entreprise: <venture_id>`. Ici
on vérifie alors que la requête ne touche que cette structure. Une route absente de `PORTEE`
est refusée : ouvrir une capacité, c'est l'ajouter ici ET poser `entreprise` au manifeste.
Sans en-tête (« Général »), rien ne change.
"""
from __future__ import annotations

import json
import re

from fastapi import HTTPException, Request

ENTETE = "x-entreprise"
_ID = re.compile(r"^[\w-]{1,64}$")

# Listes du core, par pôle, où un objet doit figurer pour appartenir à la structure.
_LISTES = {"prospect": "crm", "contrat": "contrats", "okr": "okrs", "kr": "okrs",
           "sprint": "sprints", "tache": "tasks", "budget": "budget", "prevision": "forecast"}


def _requete(nom):
    return ("requete", nom)


def _corps(nom):
    return ("corps", nom)


def _objet(sorte):
    return ("objet", sorte)


STRUCTURE = ("structure", "id")   # le {id} du chemin EST la structure
EMETTEUR = ("structure", "vid")
POLE = ("pole", "pole_id")        # le {pole_id} du chemin appartient à la structure

PORTEE: dict[tuple[str, str], tuple] = {
    ("GET", "/facturation"): _requete("venture_id"),
    ("GET", "/crm"): _requete("venture_id"),
    ("GET", "/poles"): _requete("venture_id"),
    ("GET", "/relances/apercu"): _requete("venture_id"),
    ("GET", "/relances/journal"): _requete("venture_id"),
    ("POST", "/relances/executer"): _requete("venture_id"),
    ("POST", "/facturation"): _corps("venture_id"),
    ("POST", "/crm"): _corps("venture_id"),
    ("POST", "/crm/import-lot"): _corps("venture_id"),
    ("GET", "/gestion/ventures/{id}"): STRUCTURE,
    ("GET", "/gestion/ventures/{id}/poles"): STRUCTURE,
    ("GET", "/gestion/ventures/{vid}/emetteur"): EMETTEUR,
    ("POST", "/gestion/ventures/{vid}/emetteur"): EMETTEUR,
    ("GET", "/gestion/tva/suivi"): _requete("ventureId"),
    ("POST", "/gestion/tva/simuler"): _corps("ventureId"),
    ("POST", "/gestion/tva/encaissements"): _corps("ventureId"),
    ("GET", "/facturation/{did}"): _objet("facture"),
    ("POST", "/facturation/{did}/modifier"): _objet("facture"),
    ("POST", "/facturation/{did}/statut"): _objet("facture"),
    ("POST", "/facturation/{did}/transformer"): _objet("facture"),
    ("POST", "/facturation/{did}/envoyer"): _objet("facture"),
    ("DELETE", "/facturation/{did}"): _objet("facture"),
    ("POST", "/crm/{lead_id}"): _objet("prospect"),
    ("DELETE", "/crm/{lead_id}"): _objet("prospect"),
    ("GET", "/poles/{pole_id}/contrats"): POLE,
    ("POST", "/poles/{pole_id}/contrats"): POLE,
    ("POST", "/contrats/{cid}/modifier"): _objet("contrat"),
    ("POST", "/contrats/{cid}/signer"): _objet("contrat"),
    ("DELETE", "/contrats/{cid}"): _objet("contrat"),
    ("GET", "/poles/{pole_id}/okrs"): POLE,
    ("POST", "/poles/{pole_id}/okrs"): POLE,
    ("POST", "/okrs/{oid}/modifier"): _objet("okr"),
    ("DELETE", "/okrs/{oid}"): _objet("okr"),
    ("POST", "/okrs/{oid}/resultats-cles"): _objet("okr"),
    ("POST", "/resultats-cles/{kid}/modifier"): _objet("kr"),
    ("GET", "/poles/{pole_id}/sprints"): POLE,
    ("POST", "/poles/{pole_id}/sprints"): POLE,
    ("POST", "/sprints/{sid}/modifier"): _objet("sprint"),
    ("DELETE", "/sprints/{sid}"): _objet("sprint"),
    ("GET", "/poles/{pole_id}/taches"): POLE,
    ("POST", "/poles/{pole_id}/taches"): POLE,
    ("POST", "/taches/{tid}/modifier"): _objet("tache"),
    ("DELETE", "/taches/{tid}"): _objet("tache"),
    ("GET", "/facturation/{did}/pdf"): _objet("facture"),
    ("GET", "/gestion/ventures/{id}/dossier"): STRUCTURE,
    ("POST", "/gestion/ventures/{id}/poles"): STRUCTURE,
    ("GET", "/gestion/poles/{id}"): ("pole", "id"),
    ("GET", "/gestion/poles/{pole_id}/budget"): POLE,
    ("POST", "/gestion/poles/{pole_id}/budget"): POLE,
    ("DELETE", "/gestion/budget/{id}"): _objet("budget"),
    ("GET", "/gestion/poles/{pole_id}/previsions"): POLE,
    ("POST", "/gestion/poles/{pole_id}/previsions"): POLE,
    ("DELETE", "/gestion/previsions/{id}"): _objet("prevision"),
}

# Ouvertes au Cœur seulement (un PDF n'est pas un résultat d'outil) : pas de capacité.
INTERNES = {("GET", "/facturation/{did}/pdf")}


def _refus():
    return HTTPException(403, "Hors de l'entreprise active : change d'entreprise.")


async def _lire(client, chemin):
    import main  # import tardif : main importe ce module
    return main._json_ou_erreur(await main._appel_protege(client, "GET", chemin))


async def _appartient(client, venture: str, poles: set, sorte: str, ident: str) -> bool:
    if sorte == "facture":
        items = (await _lire(client, "/api/facturation")).get("items", [])
        return any(d.get("id") == ident and d.get("poleId") in poles for d in items)
    for pole in poles:
        lignes = await _lire(client, f"/api/poles/{pole}/{_LISTES[sorte]}") or []
        if sorte == "budget":
            lignes = lignes.get("entries", []) if isinstance(lignes, dict) else []
        if sorte == "kr":
            lignes = [k for o in lignes for k in o.get("keyResults", [])]
        if any(ligne.get("id") == ident for ligne in lignes):
            return True
    return False


async def _corps_json(request: Request) -> dict:
    try:
        corps = json.loads(await request.body() or b"{}")
    except ValueError:
        raise _refus()
    return corps if isinstance(corps, dict) else {}


async def verrou(request: Request) -> None:
    import main
    venture = request.headers.get(ENTETE)
    if venture is None:
        return
    route = getattr(request.scope.get("route"), "path", None)
    regle = PORTEE.get((request.method, route))
    if regle is None or not _ID.match(venture):
        raise _refus()
    corps = await _corps_json(request) if request.method in ("POST", "PATCH", "PUT") else {}
    requete = request.query_params

    # Tout désignateur de structure présent doit être l'entreprise active.
    for nom in ("venture_id", "ventureId"):
        valeurs = requete.getlist(nom) + ([corps[nom]] if corps.get(nom) is not None else [])
        if any(v != venture for v in valeurs):
            raise _refus()

    genre, cible = regle
    if genre == "requete" and not requete.get(cible):
        raise _refus()
    if genre == "corps" and not corps.get(cible):
        raise _refus()
    if genre == "structure" and request.path_params.get(cible) != venture:
        raise _refus()

    sprints = requete.getlist("sprint_id") + ([corps["sprint_id"]] if corps.get("sprint_id") else [])
    facture_liee = corps.get("factureId")
    if not (genre in ("pole", "objet") or sprints or facture_liee):
        return
    async with await main._client(timeout=30) as client:
        poles = set(await main._carte_poles(client, venture))
        if genre == "pole" and request.path_params.get(cible) not in poles:
            raise _refus()
        a_verifier = [("sprint", s) for s in sprints]
        if facture_liee:
            a_verifier.append(("facture", facture_liee))
        if genre == "objet":
            a_verifier.append((cible, next(iter(request.path_params.values()))))
        for sorte, ident in a_verifier:
            if not await _appartient(client, venture, poles, sorte, ident):
                raise _refus()
