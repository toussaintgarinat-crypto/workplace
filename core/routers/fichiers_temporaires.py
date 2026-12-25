"""S289 — sert un fichier déposé par `fichiers_temporaires` (usage unique)."""
from fastapi import APIRouter, HTTPException, Response

import fichiers_temporaires

router = APIRouter()


@router.get("/assistant/fichier-temporaire/{jeton}/{nom}", tags=["assistant"])
def fichier_temporaire(jeton: str, nom: str):
    trouve = fichiers_temporaires.prendre(jeton)
    if not trouve:
        raise HTTPException(404, "Lien expiré.")
    return Response(trouve[1], media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{trouve[0]}"'})
