"""S287 — travailler « dans une entreprise » : contexte du tour et réglages.

Une conversation appartient à une entreprise (venture Forge), fixée à son premier message.
Pendant ses tours, `ACTIVE` porte {id, nom} : l'en-tête `X-Entreprise` part vers l'adaptateur
Forge et les outils sont restreints. Sans entreprise (« Général »), rien ne change.
"""
import json
import logging
import os
from contextvars import ContextVar
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

ACTIVE: ContextVar[dict | None] = ContextVar("entreprise_active", default=None)
CHEMIN = Path(os.getenv("ENTREPRISES_PATH", "/data/entreprises.json"))
AGENDA_MODES = ("occupe", "detail", "rien")
# Ouverts dans une entreprise, en plus des capacités Forge qui déclarent `entreprise`.
LIBRES = frozenset({"recherche_web"})
AGENDA = frozenset({"agenda_consulter", "agenda_creer_evenement", "agenda_deplacer_evenement",
                    "agenda_definir_rappels", "agenda_supprimer_evenement"})


class Indisponible(RuntimeError):
    """Forge ne répond pas : on ne devine pas les entreprises."""


def _charger() -> dict:
    try:
        d = json.loads(CHEMIN.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}


def reglage(venture_id: str) -> dict:
    return {"agenda": "occupe", "calendrier_id": None, **_charger().get(venture_id, {})}


def definir(venture_id: str, **champs) -> dict:
    d = _charger()
    d.setdefault(venture_id, {}).update(champs)
    CHEMIN.parent.mkdir(parents=True, exist_ok=True)
    CHEMIN.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    return reglage(venture_id)


async def lister(registre) -> list[dict]:
    """Les structures Forge, avec leur réglage d'agenda."""
    import catalogue
    import outils_communs

    base = catalogue.base_brique(registre, "forge")
    if not base:
        raise Indisponible("Forge n'est pas disponible.")
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{base}/gestion/ventures",
                            headers=outils_communs.entetes_forge_sortants() or None)
            r.raise_for_status()
            data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise Indisponible(f"Forge injoignable : {type(e).__name__}") from e
    lignes = data.get("resultats", []) if isinstance(data, dict) else data
    return [{"id": v["id"], "nom": v.get("nom") or "?", "agenda": reglage(v["id"])["agenda"]}
            for v in lignes]


def refus() -> str:
    return f"Tu es dans {ACTIVE.get()['nom']}, change d'entreprise."


def outils_autorises(registre) -> set:
    import outils

    forge = {n for n, c in outils._capacites_dynamiques(registre).items()
             if c.get("brique") == "forge" and c.get("entreprise")}
    return forge | LIBRES | AGENDA


def filtrer_specs(specs: list, registre) -> list:
    permis = outils_autorises(registre)
    return [s for s in specs if s["function"]["name"] in permis]


def cadrer(nom: str, args: dict, registre) -> dict:
    """Refuse ce qui sort de l'entreprise active et impose son identifiant. ValueError = refus."""
    import outils

    if nom not in outils_autorises(registre):
        raise ValueError(refus())
    cap = outils._capacites_dynamiques(registre).get(nom) or {}
    param = cap.get("entreprise")
    if not isinstance(param, str):
        return args
    if args.get(param) not in (None, "", ACTIVE.get()["id"]):
        raise ValueError(refus())
    return {**args, param: ACTIVE.get()["id"]}
