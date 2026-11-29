"""Faux GlitchTip (httpx.MockTransport) — formes réelles mesurées sur GlitchTip 6.2.6
(docs/s249/spike-glitchtip.md) : 401 sans jeton, 404 issue inconnue, 200 + liste vide
pour un projet inconnu."""
import httpx

_JETON = "jeton-de-test"


def faux(issues: list, evenements: dict, **_) -> httpx.MockTransport:
    def h(req: httpx.Request) -> httpx.Response:
        if req.headers.get("authorization") != f"Bearer {_JETON}":
            return httpx.Response(401, json={"detail": "Informations d'authentification non fournies."})
        chemin = req.url.path
        if chemin.endswith("/issues/") and "/projects/" in chemin:
            slug = chemin.rstrip("/").split("/")[-2]
            return httpx.Response(200, json=[i for i in issues if i["project"]["slug"] == slug])
        if chemin.endswith("/events/latest/"):
            iid = chemin.rstrip("/").split("/")[-3]
            if iid in evenements:
                return httpx.Response(200, json=evenements[iid])
            return httpx.Response(404, json={"detail": "Introuvable."})
        return httpx.Response(404)
    return httpx.MockTransport(h)
