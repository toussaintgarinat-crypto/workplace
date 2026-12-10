"""Questions de cadrage et brouillon d'e-mail, DÉTERMINISTES (pas de LLM).

Les champs que l'analyse n'a pas pu remplir deviennent des questions pour le prospect. On en
pose peu (le prospect doit avoir envie de répondre) et dans l'ordre de leur utilité pour
chiffrer. Le brouillon est relu et envoyé par l'humain : rien ne part tout seul."""
from __future__ import annotations

import re

# Ordre d'utilité pour chiffrer et cadrer ; le reste n'est demandé qu'en dernier recours.
PRIORITE = ["p1q1", "p2q1", "p2q5", "p2q2", "p2q6", "p3q1", "p2q7", "p1q4", "p3q5", "p1q3", "p3q3"]
MAX_QUESTIONS = 6


# Le questionnaire d'App Builder tutoie (outil interne) ; un e-mail à un prospect vouvoie.
_VOUVOIEMENT = [(r"\bdois-tu\b", "devez-vous"), (r"\bas-tu\b", "avez-vous"), (r"\bveux-tu\b", "souhaitez-vous"),
                (r"\bton\b", "votre"), (r"\bta\b", "votre"), (r"\btes\b", "vos"), (r"\bDois-tu\b", "Devez-vous")]


def vouvoyer(texte: str) -> str:
    for motif, remplacement in _VOUVOIEMENT:
        texte = re.sub(motif, remplacement, texte)
    return texte


def _question_texte(q: dict) -> str:
    texte = vouvoyer(q["texte"].strip())
    if q.get("options"):
        choix = " / ".join(o["libelle"] for o in q["options"])
        texte += f" ({choix})"
    return texte


def questions_de_cadrage(reponses: dict, schema: dict[str, dict]) -> list[dict]:
    """`reponses` : {id: {"valeur", "confiance"}}. Une question est posée si la valeur est inconnue."""
    inconnus = [i for i, r in reponses.items() if r.get("confiance") == "inconnu" and i in schema]
    ordre = [i for i in PRIORITE if i in inconnus] + [i for i in inconnus if i not in PRIORITE]
    return [{"id": i, "texte": _question_texte(schema[i])} for i in ordre[:MAX_QUESTIONS]]


def brouillon_mail(questions: list[dict]) -> str:
    """Brouillon sans nom ni e-mail (aucune donnée personnelle stockée ici) : l'humain personnalise."""
    if not questions:
        return ""
    lignes = [
        "Bonjour,",
        "",
        "Merci pour votre demande. Pour vous préparer une proposition adaptée, "
        "quelques précisions nous seraient utiles :",
        "",
    ]
    lignes += [f"{n}. {q['texte']}" for n, q in enumerate(questions, 1)]
    lignes += ["", "Quelques lignes suffisent, même approximatives : nous affinerons ensemble.", "", "Cordialement,"]
    return "\n".join(lignes)
