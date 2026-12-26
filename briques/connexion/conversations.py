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
# d'appeler ses outils : il ne relit que les tout derniers échanges, et rien après une pause.
RECENTS = 6
PAUSE_S = 10 * 60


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
    return _sans_date(_lire(reseau, id_externe))


def charger_recent(reseau: str, id_externe: str) -> list:
    """Les derniers échanges seulement, et aucun si le dernier date d'avant la pause."""
    msgs = _lire(reseau, id_externe)
    if not msgs or time.time() - msgs[-1].get("t", 0) > PAUSE_S:
        return []
    return _sans_date(msgs[-RECENTS:])


def ajouter(reseau: str, id_externe: str, role: str, contenu: str) -> list:
    """Ajoute un message au fil et persiste (en gardant les `_max()` derniers)."""
    msgs = _lire(reseau, id_externe)
    msgs.append({"role": role, "content": contenu, "t": time.time()})
    if len(msgs) > _max():
        msgs = msgs[-_max():]
    stockage.ecrire_json(_nom(reseau, id_externe), {"messages": msgs})
    return _sans_date(msgs)


def effacer(reseau: str, id_externe: str) -> None:
    """Oublie le fil d'un interlocuteur (repart de zéro)."""
    stockage.ecrire_json(_nom(reseau, id_externe), {"messages": []})
