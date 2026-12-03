"""Déclencheurs entrants : création/liste/suppression (session) + réception publique (Bearer)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

import auth
import contexte_tenant
import declencheurs
import proactif
from etat import registre

router = APIRouter(prefix="/declencheurs", tags=["declencheurs"])
_ID = r"^[0-9a-f]{32}$"
MAX_OCTETS = 16_384


class Nouveau(BaseModel):
    nom: str = Field(min_length=1, max_length=80)


# Session + anti-CSRF (401 plutôt que 303 : appelées en fetch) ; l'identité vient du contexte de
# tenant (même source que les outils de l'assistant → mêmes déclencheurs des deux côtés).
_GARDE = [Depends(auth.exiger_session_api), Depends(contexte_tenant.lire_contexte_tenant)]


def _user() -> str:
    return contexte_tenant.contexte_actuel().utilisateur


@router.post("", dependencies=_GARDE)
async def creer(corps: Nouveau):
    """Le secret est renvoyé UNE SEULE FOIS : il n'est plus récupérable ensuite."""
    return declencheurs.creer(_user(), corps.nom)


@router.get("", dependencies=_GARDE)
async def lister():
    return {"declencheurs": declencheurs.lister(_user())}


@router.delete("/{did}", dependencies=_GARDE)
async def supprimer(did: str):
    if not declencheurs.supprimer(_user(), did):
        raise HTTPException(404, "Déclencheur introuvable.")
    return {"ok": True}


@router.post("/{did}/recevoir")
async def recevoir(did: str, request: Request, authorization: str | None = Header(None),
                   x_event_id: str | None = Header(None)):
    secret = authorization[7:] if authorization and authorization[:7].lower() == "bearer " else None
    d = declencheurs.authentifier(did, secret)
    if not d:
        raise HTTPException(401, "Déclencheur ou secret invalide.")
    if declencheurs.limite_atteinte(did):
        raise HTTPException(429, "Trop de réceptions, réessayez dans une minute.")
    brut = await request.body()
    if len(brut) > MAX_OCTETS:
        raise HTTPException(413, "Contenu trop volumineux.")
    if declencheurs.deja_vu(did, x_event_id):
        return {"ok": True, "doublon": True}
    texte = declencheurs.texte_recu(brut)
    titre = f"Déclencheur « {d['nom']} »"
    proactif._ajouter("declencheur", titre, texte, f"declencheur:{did}:{x_event_id or ''}")
    await proactif._pousser_messagerie(registre, titre, texte, d["utilisateur"])
    declencheurs.noter_reception(did)
    return {"ok": True}
