"""S292 — paquet de questions d'un thème, PROPOSÉ par la Gateway. Rien n'est enregistré ici :
le restaurateur relit. Repli honnête : liste vide et une note."""
from __future__ import annotations

import random

import carte_ia
import soiree_domaine as d

PROMPT = (
    "Tu prépares une soirée à thème dans un restaurant. Tu écris des questions à 4 choix, en "
    "français, sur des faits SÛRS et vérifiables : en cas de doute, choisis une autre question. "
    "Une seule réponse est juste, les trois autres sont plausibles. Ne cite aucune parole de chanson."
)


async def proposer(theme: str, blindtest: bool, nombre: int = 10) -> dict:
    nombre = max(1, min(int(nombre), 30))
    blind = ("C'est un BLIND TEST : la question porte sur un extrait que l'animateur va faire "
             "entendre, et ne doit donc pas nommer le morceau. Ajoute \"reference\" : le morceau à "
             "lancer (titre, artiste ou film).\n" if blindtest else "")
    tache = (f"Thème : {theme}\n{blind}Écris {nombre} questions. Réponds UNIQUEMENT par un tableau "
             'JSON [{"texte":"...","choix":["...","...","...","..."],"bonne":0,"reference":""}].')
    try:
        brut = carte_ia._extraire_json_liste(await carte_ia._completer(PROMPT, tache)) or []
    except Exception:  # noqa: BLE001 — le restaurateur peut toujours saisir à la main
        return {"questions": [], "note": "Assistant injoignable : saisissez les questions à la main."}
    questions = []
    for q in (d.question_propre(o, blindtest) for o in brut):
        if q:
            juste = q["choix"][q["bonne"]]
            random.shuffle(q["choix"])      # les modèles mettent volontiers la bonne en premier
            q["bonne"] = q["choix"].index(juste)
            questions.append(q)
    questions = questions[:nombre]
    return {"questions": questions,
            "note": "Relisez avant de lancer : l'assistant peut se tromper." if questions
            else "Aucune question exploitable : relancez ou saisissez à la main."}
