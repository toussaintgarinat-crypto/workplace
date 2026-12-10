"""Brique « app-builder » (port 6320) — sert Strategic App Builder Studio (page statique).

`index.html` et `questionnaire.json` sont COPIÉS depuis le dépôt strategic-app-builder par
`scripts/publier-vers-workplace.sh` : ne pas les éditer ici. Aucune logique métier, aucune donnée :
les projets restent dans le navigateur de l'utilisateur (localStorage). Outil sans authentification
propre → à garder derrière le mesh."""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

RACINE = Path(__file__).parent
app = FastAPI(title="App Builder", version="0.1.0")


@app.get("/sante")
@app.get("/health")
def sante():
    return {"status": "ok", "brique": "app-builder", "page": (RACINE / "index.html").exists(),
            "questionnaire": (RACINE / "questionnaire.json").exists()}


@app.get("/")
@app.get("/index.html")
def page():
    f = RACINE / "index.html"
    if not f.exists():
        raise HTTPException(503, "index.html absent : lancer scripts/publier-vers-workplace.sh (strategic-app-builder).")
    return FileResponse(f, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/questionnaire.json")
def questionnaire():
    f = RACINE / "questionnaire.json"
    if not f.exists():
        raise HTTPException(503, "questionnaire.json absent : lancer scripts/publier-vers-workplace.sh.")
    return FileResponse(f, media_type="application/json", headers={"Cache-Control": "no-cache"})


# Fichiers PWA référencés par index.html (liste blanche : rien d'autre n'est servi depuis le dossier).
_STATIQUES = {"icone.svg": "image/svg+xml", "manifest.webmanifest": "application/manifest+json"}


@app.get("/{nom}")
def statique(nom: str):
    f = RACINE / nom
    if nom not in _STATIQUES or not f.exists():
        raise HTTPException(404, "Introuvable.")
    return FileResponse(f, media_type=_STATIQUES[nom], headers={"Cache-Control": "no-cache"})
