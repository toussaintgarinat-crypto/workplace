"""Outils du domaine « déclencheurs entrants » (S263) : l'assistant crée/liste/supprime les
webhooks qui lui permettent de recevoir un signal d'un système externe.

Outils CÂBLÉS dans le Cœur (le module `declencheurs` est dans le Cœur, pas dans une brique).
Écrire = action confirmée (porte `confirme`). Chaque personne ne voit que ses déclencheurs.
"""
import json

import contexte_tenant
import declencheurs
from outils_communs import _confirmation

NOMS = ("declencheur_lister", "declencheur_creer", "declencheur_supprimer")


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


async def dispatch(nom: str, args: dict, registre, client) -> str | None:
    if nom not in NOMS:
        return None
    args = args or {}
    user = contexte_tenant.contexte_actuel().utilisateur

    if nom == "declencheur_lister":
        return _j({"declencheurs": declencheurs.lister(user)})

    if nom == "declencheur_creer":
        libelle = (args.get("nom") or "").strip()
        if not libelle:
            return "Précise le nom du déclencheur (paramètre « nom »), ex. « build CI »."
        if not args.get("confirme"):
            return _confirmation("declencheur_creer", libelle)
        d = declencheurs.creer(user, libelle)
        return _j({
            "id": d["id"], "nom": d["nom"], "secret": d["secret"],
            "chemin": f"/declencheurs/{d['id']}/recevoir",
            "message": ("Déclencheur créé. Montre le secret à la personne UNE SEULE FOIS, tel quel, "
                        "puis ne le répète plus : il n'est plus récupérable. Appel : POST sur le chemin "
                        "avec l'en-tête « Authorization: Bearer <secret> » ; « X-Event-Id » évite les doublons."),
        })

    did = (args.get("id") or "").strip()
    if not did:
        return "Précise l'identifiant du déclencheur (paramètre « id », voir declencheur_lister)."
    if not args.get("confirme"):
        return _confirmation("declencheur_supprimer", did)
    return _j({"ok": declencheurs.supprimer(user, did)})
