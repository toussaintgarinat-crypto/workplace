"""Couche d'intentions (S259) — arbre domaine > sous-domaine > carte, au-dessus des briques.

Structure inspirée de l'annuaire Kompa (organiser par CE QUE L'UTILISATEUR VEUT FAIRE, pas par
outil). Contenu propre à Workplace : `intentions.json`. Les briques se rattachent à une carte
via `carte` dans leur manifest (capacité > défaut de la brique). Une carte SANS capacité est un
MANQUE détecté (déclencheur futur de la veille GitHub : on ne fait ici que le LISTER).

Module PUR : aucune E/S réseau, aucune dépendance au Cœur (testable seul)."""
from __future__ import annotations

import json
import os

CHEMIN = os.path.join(os.path.dirname(__file__), "intentions.json")


def charger_taxonomie(chemin: str | None = None) -> dict:
    with open(chemin or CHEMIN, encoding="utf-8") as f:
        return json.load(f)


def cartes_index(tax: dict) -> dict[str, dict]:
    """id de carte -> {carte..., domaine, sous_domaine}."""
    idx: dict[str, dict] = {}
    for d in tax.get("domaines", []):
        for sd in d.get("sous_domaines", []):
            for c in sd.get("cartes", []):
                idx[c["id"]] = {**c, "domaine": d["id"], "sous_domaine": sd["id"]}
    return idx


def valider(tax: dict) -> list[str]:
    """Erreurs de forme de la taxonomie ([] = valide) : ids uniques, champs requis."""
    erreurs: list[str] = []
    vus: set[str] = set()

    def _uniq(kind: str, ident):
        if not ident:
            erreurs.append(f"{kind} sans id")
        elif (kind, ident) in vus:
            erreurs.append(f"{kind} en double : {ident}")
        else:
            vus.add((kind, ident))

    for d in tax.get("domaines", []):
        _uniq("domaine", d.get("id"))
        if not d.get("label"):
            erreurs.append(f"domaine {d.get('id')} sans label")
        for sd in d.get("sous_domaines", []):
            _uniq("sous-domaine", sd.get("id"))
            for c in sd.get("cartes", []):
                _uniq("carte", c.get("id"))
                for cle in ("label", "description"):
                    if not c.get(cle):
                        erreurs.append(f"carte {c.get('id')} sans {cle}")
    return erreurs


def arbre(tax: dict, capacites: list[dict]) -> dict:
    """Vue générée : taxonomie + capacités du catalogue (entrées de `collecter_capacites`).

    Chaque carte reçoit ses capacités (`capacites`), ses briques, `manque` (aucune capacité) et
    ses `pistes`. Les capacités sans `carte` sont comptées dans `non_classees` ; une `carte`
    qui n'existe pas dans la taxonomie est listée dans `cartes_inconnues` (jamais d'exception :
    migration progressive)."""
    idx = cartes_index(tax)
    par_carte: dict[str, list[dict]] = {}
    non_classees: list[dict] = []
    inconnues: dict[str, int] = {}
    for cap in capacites:
        carte = cap.get("carte")
        if not carte:
            non_classees.append(cap)
        elif carte not in idx:
            inconnues[carte] = inconnues.get(carte, 0) + 1
            non_classees.append(cap)
        else:
            par_carte.setdefault(carte, []).append(cap)

    domaines = []
    for d in tax.get("domaines", []):
        sds = []
        for sd in d.get("sous_domaines", []):
            cartes = []
            for c in sd.get("cartes", []):
                caps = par_carte.get(c["id"], [])
                cartes.append({
                    "id": c["id"], "label": c["label"], "description": c["description"],
                    "capacites": sorted(x["nom"] for x in caps),
                    "briques": sorted({x["brique"] for x in caps}),
                    "manque": not caps,
                    "pistes": list(c.get("pistes") or []),
                })
            sds.append({"id": sd["id"], "label": sd["label"], "icone": sd.get("icone", ""),
                        "cartes": cartes})
        domaines.append({"id": d["id"], "label": d["label"], "icone": d.get("icone", ""),
                         "sous_domaines": sds})
    return {
        "domaines": domaines,
        "non_classees": {"total": len(non_classees),
                         "briques": sorted({x["brique"] for x in non_classees})},
        "cartes_inconnues": inconnues,
    }


def manques(vue: dict) -> list[dict]:
    """Cartes sans aucune capacité : ce que Workplace ne sait pas (encore) faire."""
    out = []
    for d in vue["domaines"]:
        for sd in d["sous_domaines"]:
            for c in sd["cartes"]:
                if c["manque"]:
                    out.append({"id": c["id"], "label": c["label"], "description": c["description"],
                                "domaine": d["label"], "sous_domaine": sd["label"],
                                "pistes": c["pistes"]})
    return out


def resume(vue: dict, domaine: str | None = None) -> dict:
    """Vue COMPACTE pour l'assistant (outil `mes_intentions`) : par domaine, les cartes avec leurs
    capacités, ou « MANQUE ». `domaine` (id ou label, insensible à la casse) restreint à un domaine."""
    cible = (domaine or "").strip().lower()
    doms = []
    for d in vue["domaines"]:
        if cible and cible not in (d["id"].lower(), d["label"].lower()):
            continue
        cartes = []
        for sd in d["sous_domaines"]:
            for c in sd["cartes"]:
                cartes.append({"carte": c["label"], "id": c["id"],
                               "capacites": c["capacites"] or "MANQUE (aucune capacité)"})
        doms.append({"domaine": d["label"], "id": d["id"], "cartes": cartes})
    return {"domaines": doms, "non_classees": vue["non_classees"],
            "manques": [m["label"] for m in manques(vue)]}
