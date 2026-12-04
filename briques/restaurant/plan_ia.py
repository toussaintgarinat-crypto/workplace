"""Plan de salle depuis des images d'une vidéo de la salle (S269b/S272).

Le navigateur extrait ~12 images de la vidéo ; ce module les envoie à un modèle capable de
lire des images (Gateway, OpenAI-compatible) et en tire une PROPOSITION de plan : tables avec
position approximative (% du plan), forme et places. Il ne touche JAMAIS la base : le patron
valide puis applique. Repli HONNÊTE : modèle injoignable / réponse illisible → plan vide + note,
jamais de table inventée."""
from __future__ import annotations

import json
import os
import re

import httpx

import domaine

GATEWAY_URL = os.getenv("GATEWAY_URL", "http://host.docker.internal:4001")
GATEWAY_KEY = os.getenv("GATEWAY_KEY", "")
# Modèles essayés dans l'ordre (CSV). Mesuré sur le HP : nemotron-3.5-super-vl retrouve les tables
# d'une image de test (nombre, forme, places) ; gemma-4 est parfois limité (429) → repli.
MODELES = [m.strip() for m in os.getenv(
    "PLAN_VISION_MODEL", "free/nvidia/nemotron-3.5-super-vl,free/google/gemma-4-31b-it").split(",") if m.strip()]
MODELE = MODELES[0] if MODELES else ""

MAX_IMAGES = 16
MAX_OCTETS_IMAGE = 700_000
MAX_OCTETS_TOTAL = 8_000_000
MAX_TABLES = 60
_PREFIXES = ("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,")

PROMPT = (
    "Tu reçois des images extraites d'une vidéo qui filme la salle d'un restaurant. "
    "Établis un PLAN SCHÉMATIQUE VU DU DESSUS : liste chaque table DISTINCTE (une même table vue "
    "sur plusieurs images ne compte qu'une fois). Pour chacune : x et y entre 0 et 100 (x de la "
    "gauche vers la droite de la salle, y du fond vers l'entrée, positions RELATIVES entre tables), "
    "forme (carree, ronde ou rect), places (nombre de chaises estimé). Règles STRICTES : n'invente "
    "aucune table ; si tu ne peux pas en repérer, réponds une liste vide ; ne compte ni comptoir "
    "ni mobilier non-table. Réponds UNIQUEMENT par un JSON : "
    '{"tables":[{"x":20,"y":30,"forme":"ronde","places":4}]}'
)


def verifier_images(images: list) -> str | None:
    """Message d'erreur si le lot est invalide (nombre, format, taille), sinon None."""
    if not images:
        return "Aucune image."
    if len(images) > MAX_IMAGES:
        return f"Trop d'images (maximum {MAX_IMAGES})."
    total = 0
    for im in images:
        if not isinstance(im, str) or not im.startswith(_PREFIXES):
            return "Format d'image non pris en charge (JPEG, PNG ou WebP)."
        taille = len(im) * 3 // 4
        if taille > MAX_OCTETS_IMAGE:
            return "Une image est trop lourde."
        total += taille
    return "Lot d'images trop lourd." if total > MAX_OCTETS_TOTAL else None


def extraire_tables(txt: str) -> list | None:
    txt = re.sub(r"```(json)?", "", txt or "")
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        return None
    try:
        t = json.loads(m.group(0)).get("tables")
    except Exception:  # noqa: BLE001
        return None
    return t if isinstance(t, list) else None


def tables_propres(brut: list) -> list:
    """Tables valides : position bornée, forme/places sûres, doublons proches fusionnés."""
    out: list = []
    for o in brut:
        if not isinstance(o, dict):
            continue
        x, y = domaine.borner_pct(o.get("x")), domaine.borner_pct(o.get("y"))
        if x is None or y is None:
            continue
        try:
            places = max(1, min(20, int(o.get("places") or 4)))
        except (TypeError, ValueError):
            places = 4
        if any(abs(t["x"] - x) < 4 and abs(t["y"] - y) < 4 for t in out):
            continue                                   # même table vue deux fois
        out.append({"x": x, "y": y, "forme": domaine.normaliser_forme(o.get("forme")),
                    "places": places})
        if len(out) >= MAX_TABLES:
            break
    return sorted(out, key=lambda t: (round(t["y"] / 15), t["x"]))   # lecture par rangées


async def proposer(images: list[str]) -> dict:
    """{tables, genere_par, note}. Jamais d'exception : en cas d'échec, plan vide + explication."""
    vide = {"tables": [], "genere_par": "aucun"}
    contenu = [{"type": "text", "text": f"{len(images)} images de la salle, dans l'ordre de la vidéo."}]
    contenu += [{"type": "image_url", "image_url": {"url": im}} for im in images]
    headers = {"Authorization": f"Bearer {GATEWAY_KEY}"} if GATEWAY_KEY else {}
    derniere = ""
    txt, modele = None, ""
    for modele in MODELES:
        payload = {"model": modele, "temperature": 0.1,
                   "messages": [{"role": "system", "content": PROMPT},
                                {"role": "user", "content": contenu}]}
        try:
            async with httpx.AsyncClient(timeout=120) as c:
                r = await c.post(f"{GATEWAY_URL}/v1/chat/completions", json=payload, headers=headers)
                r.raise_for_status()
                txt = r.json()["choices"][0]["message"]["content"] or ""
            break
        except Exception as e:  # noqa: BLE001
            derniere, txt = str(e)[:100], None
    if txt is None:
        return {**vide, "note": "Le modèle d'analyse d'images est indisponible : placez vos tables "
                                f"à la main. ({derniere})"}
    brut = extraire_tables(txt)
    if brut is None:
        return {**vide, "note": "La réponse du modèle est illisible : placez vos tables à la main."}
    tables = tables_propres(brut)
    note = ("" if tables else "Aucune table repérée : filmez plus lentement, salle bien éclairée, "
                              "ou placez-les à la main.")
    return {"tables": tables, "genere_par": modele, "note": note}
