"""S292 — règles pures des soirées à thème : une question valide, un classement."""
from __future__ import annotations

MODES = ("table", "individuel")
NB_CHOIX = 4
EXPIRATION_H = 12          # une soirée oubliée ouverte est close
VISIBLE_MIN = 30           # classement final visible après la fin
CONSERVATION_J = 365


def _texte(v, maxi: int) -> str:
    return str(v if v is not None else "").strip()[:maxi]


def question_propre(o, blindtest: bool) -> dict | None:
    """Question normalisée, ou None si elle n'est pas jouable."""
    if not isinstance(o, dict) or not isinstance(o.get("choix"), list):
        return None
    texte = _texte(o.get("texte"), 300)
    choix = [_texte(c, 120) for c in o["choix"]]
    bonne = o.get("bonne")
    reference = _texte(o.get("reference"), 200)
    if (not texte or len(choix) != NB_CHOIX or not all(choix)
            or len({c.lower() for c in choix}) != NB_CHOIX
            or type(bonne) is not int or not 0 <= bonne < NB_CHOIX
            or (blindtest and not reference)):
        return None
    return {"texte": texte, "choix": choix, "bonne": bonne, "reference": reference}


def classement(participants: list[dict], reponses: list[dict]) -> list[dict]:
    """1 point par bonne réponse ; les ex æquo partagent leur rang (1, 1, 3)."""
    scores = {p["id"]: 0 for p in participants}
    for r in reponses:
        if r.get("correcte") and r["participant_id"] in scores:
            scores[r["participant_id"]] += 1
    lignes = sorted(({"id": p["id"], "nom": p["nom"], "table_numero": p["table_numero"],
                      "score": scores[p["id"]]} for p in participants),
                    key=lambda x: (-x["score"], x["nom"].lower()))
    for i, ligne in enumerate(lignes):
        ex = i and lignes[i - 1]["score"] == ligne["score"]
        ligne["rang"] = lignes[i - 1]["rang"] if ex else i + 1
    return lignes
