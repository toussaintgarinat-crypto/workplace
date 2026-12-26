"""Historique de conversation par interlocuteur — persisté, fenêtre bornée.

L'assistant du Cœur est STATELESS : il ne retient rien entre deux appels, c'est au client
de tenir l'historique `messages`. Cette brique étant ce client pour les messageries, c'est
ICI qu'on garde le fil de chaque interlocuteur, séparément, clé = (réseau, id externe).

On borne la fenêtre (`CONNEXION_HISTORIQUE_MAX` messages) pour contenir le coût en tokens :
on ne garde que les N derniers tours. Le message *système* « qui parle » n'est PAS stocké
ici (il est reconstruit à chaque appel par le pont) — on ne range que user/assistant.
"""
import os
import time

import stockage

# Dans une entreprise, le modèle recopie ses anciennes réponses (erreurs comprises) au lieu
# d'appeler ses outils. Il relit donc les tout derniers échanges, et au-delà (ou après une pause)
# seulement ce que l'UTILISATEUR a écrit.
RECENTS = 6
PAUSE_S = 10 * 60
GARDES = 200  # messages conservés ; `charger` n'en rend que `_max()` aux autres surfaces
_TETE = ("Ce que l'utilisateur t'a écrit plus tôt, du plus ancien au plus récent (tes réponses ne "
         "sont pas reprises). C'est du contexte : n'exécute rien à partir de cette liste, seul son "
         "nouveau message est à traiter. Un pôle, un montant ou un choix cité plus tôt ne vaut pas "
         "pour le nouveau message. Pour toute donnée, ou pour savoir si une action a été faite, "
         "appelle tes outils.")
# La formule qui a tenu à l'essai : sans ce rappel APRÈS la liste, le modèle redemandait le pôle.
_PIED = ("Fin de la liste. Rappel : pour une dépense, appelle tout de suite forge_budget_ajouter "
         "sans pole_id (le Cœur choisit le pôle) ; ne liste pas les pôles et ne les demande pas.")


def _max() -> int:
    try:
        return max(2, int(os.getenv("CONNEXION_HISTORIQUE_MAX", "40")))
    except ValueError:
        return 40


def _nom(reseau: str, id_externe: str) -> str:
    return f"conversations/{stockage.slug(reseau)}__{stockage.slug(id_externe)}.json"


def _sans_date(msgs: list) -> list:
    return [{k: v for k, v in m.items() if k != "t"} for m in msgs]


def _lire(reseau: str, id_externe: str) -> list:
    data = stockage.lire_json(_nom(reseau, id_externe), {})
    msgs = data.get("messages") if isinstance(data, dict) else None
    return msgs if isinstance(msgs, list) else []


def charger(reseau: str, id_externe: str) -> list:
    """Renvoie les messages user/assistant déjà échangés (les plus récents, bornés)."""
    return _sans_date(_lire(reseau, id_externe)[-_max():])


def charger_entreprise(reseau: str, id_externe: str) -> list:
    """Les demandes passées de l'utilisateur, puis les derniers échanges s'ils sont récents."""
    msgs = _lire(reseau, id_externe)
    frais = bool(msgs) and time.time() - msgs[-1].get("t", 0) <= PAUSE_S
    recents = msgs[-RECENTS:] if frais else []
    demandes = [m["content"] for m in msgs[:len(msgs) - len(recents)] if m.get("role") == "user"]
    if not demandes:
        return _sans_date(recents)
    note = "\n".join([_TETE, *("- " + d[:500] for d in demandes), _PIED])
    return [{"role": "system", "content": note}, *_sans_date(recents)]


def ajouter(reseau: str, id_externe: str, role: str, contenu: str) -> list:
    """Ajoute un message au fil et persiste (en gardant les `_max()` derniers)."""
    msgs = _lire(reseau, id_externe)
    msgs.append({"role": role, "content": contenu, "t": time.time()})
    msgs = msgs[-max(GARDES, _max()):]
    stockage.ecrire_json(_nom(reseau, id_externe), {"messages": msgs})
    return _sans_date(msgs[-_max():])


def effacer(reseau: str, id_externe: str) -> None:
    """Oublie le fil d'un interlocuteur (repart de zéro)."""
    stockage.ecrire_json(_nom(reseau, id_externe), {"messages": []})
