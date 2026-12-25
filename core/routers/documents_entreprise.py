"""S289 — dépôt d'un fichier reçu par le bot d'une entreprise (appel du pont Telegram).

Même clé partagée que les approbations : seuls le Cœur et la brique connexion la connaissent.
"""
import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

import entreprises
from etat import registre
from routers.approbations import exiger_cle_depot

router = APIRouter()
TAILLE_MAX = 20 * 1024 * 1024  # limite de getFile chez Telegram


@router.post("/entreprises/{venture_id}/documents", tags=["assistant"],
             dependencies=[Depends(exiger_cle_depot)])
async def deposer(venture_id: str, fichier: UploadFile = File(...)):
    contenu = await fichier.read(TAILLE_MAX + 1)
    if len(contenu) > TAILLE_MAX:
        raise HTTPException(413, "Fichier trop grand (max 20 Mo).")
    try:
        return await entreprises.ranger_document(
            registre, venture_id, fichier.filename or "fichier", contenu, fichier.content_type)
    except (entreprises.Indisponible, httpx.HTTPError) as e:
        raise HTTPException(503, f"Rangement impossible : {e}") from e
