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
