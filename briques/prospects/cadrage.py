"""Paquet de cadrage d'un dossier VALIDÉ : un document (Markdown, puis PDF via la brique `export`) que l'humain
relit avant de construire à la main. Déterministe : aucun LLM, aucun coût. Aucune donnée de contact : elles restent
dans D1 (le document renvoie au numéro de la demande dans l'espace admin du site)."""
from __future__ import annotations

import datetime
import os

import httpx

PHASES = {"phase1": "Processus", "phase2": "Technique", "phase3": "Business", "phase4": "Vision"}


class ExportIndisponible(Exception):
    pass


def _libelle(q: dict, valeur) -> str:
    options = {o["valeur"]: o["libelle"] for o in q.get("options", [])}
    if isinstance(valeur, list):
        return ", ".join(str(options.get(v, v)) for v in valeur)
    return str(options.get(valeur, valeur))


def _date(ts) -> str:
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%d/%m/%Y")
    except (TypeError, ValueError, OSError):
        return "date inconnue"


def construire_markdown(d: dict, schema: dict[str, dict]) -> tuple[str, str]:
    """Renvoie (titre, markdown). `d` est un dossier de `stockage.lire`."""
    titre = f"Dossier de cadrage — demande {d['source']} n° {d['source_id']}"
    motif = "acompte reçu" if d.get("motif_validation") == "acompte" else "validation manuelle"
    note = f" — « {d['note_validation']} »" if d.get("note_validation") else ""
    declarees, deduites, inconnues = [], [], []
    for qid, q in schema.items():
        r = d["reponses"].get(qid) or {}
        conf = r.get("confiance")
        if conf == "inconnu" or r.get("valeur") in (None, "", []):
            inconnues.append(q)
        else:
            ligne = f"- **{q['texte']}** {_libelle(q, r['valeur'])}"
            (declarees if conf == "declare" else deduites).append(ligne)
    md = [f"# {titre}", "",
          f"**Statut : validé** ({motif}, le {_date(d.get('valide_a'))}){note}", "",
          "> Ce document est un point de départ à relire, pas un engagement. Les coordonnées du prospect ne sont pas ici : "
          f"retrouver la demande n° {d['source_id']} dans l'espace admin du site.", ""]
    if d.get("resume"):
        md += ["## Ce que veut le prospect", "", d["resume"], ""]
    md += [f"## Déclaré par le prospect ({len(declarees)})", ""] + (declarees or ["_Rien de déclaré explicitement._"]) + [""]
    md += [f"## Déduit — à confirmer avant tout engagement ({len(deduites)})", ""] + (deduites or ["_Aucune déduction._"]) + [""]
    qs = d.get("questions") or []
    md += [f"## À clarifier ({len(inconnues)} inconnues)", ""]
    if qs:
        md += ["Questions prioritaires :", ""] + [f"{n}. {q['texte']}" for n, q in enumerate(qs, 1)] + [""]
    autres = [q for q in inconnues if q["id"] not in {x["id"] for x in qs}]
    if autres:
        par_phase: dict[str, list[str]] = {}
        for q in autres:
            par_phase.setdefault(PHASES.get(q.get("phase"), "Autre"), []).append(q["texte"])
        md += ["Autres points non renseignés :", ""] + [f"- _{ph}_ : " + " · ".join(t) for ph, t in par_phase.items()] + [""]
    md += ["## Suite", "", "1. Relire les réponses déduites avec le prospect.", "2. Répondre aux questions prioritaires.",
           "3. Chiffrer puis construire à la main (rien n'est généré automatiquement)."]
    return titre, "\n".join(md) + "\n"


def configure() -> bool:
    return bool(os.getenv("EXPORT_URL", "").strip())


def rendre_pdf(titre: str, markdown: str, client: httpx.Client | None = None) -> bytes:
    """Fait rendre le Markdown par la brique `export` (POST /pdf puis GET du fichier). Lève ExportIndisponible."""
    base = os.getenv("EXPORT_URL", "").strip().rstrip("/")
    if not base:
        raise ExportIndisponible("Brique export non configurée (EXPORT_URL).")
    cle = os.getenv("EXPORT_KEY", "").strip()
    entetes = {"X-API-Key": cle} if cle else {}
    c = client or httpx
    try:
        r = c.post(base + "/pdf", json={"titre": titre, "markdown": markdown, "theme": "livre"}, headers=entetes, timeout=60)
        if r.status_code != 200:
            raise ExportIndisponible(f"Brique export : HTTP {r.status_code}.")
        url = r.json()["url"]
        f = c.get(base + url, headers=entetes, timeout=60)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise ExportIndisponible("Brique export injoignable ou réponse illisible.") from None
    if f.status_code != 200 or not f.content.startswith(b"%PDF"):
        raise ExportIndisponible("Brique export : fichier PDF invalide.")
    return f.content
