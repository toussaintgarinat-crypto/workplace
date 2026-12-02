"""Fournisseurs de signature : interface abstraite + simulé (défaut) + Documenso.

Le réel n'est JAMAIS activé par détection silencieuse : SIGNATURE_MODE=reel ET DOCUMENSO_API_TOKEN.
Documenso est utilisé NON MODIFIÉ, par son API v2 (licence AGPL-3.0 : aucun fork).

Sources de l'API (docs.documenso.com, lues le 2026-12-02) :
  - auth : en-tête `Authorization: api_xxx` (sans « Bearer »), token par équipe ;
  - POST /api/v2/envelope/create (multipart : `payload` JSON + `files`), /envelope/distribute,
    /envelope/cancel, GET /envelope/{id} ; statuts DRAFT|PENDING|COMPLETED|REJECTED|CANCELLED ;
  - webhooks : secret PARTAGÉ en clair dans `X-Documenso-Secret` (pas de HMAC, pas d'horodatage).
NON VÉRIFIÉ (à valider sur une instance réelle) : la forme exacte de la réponse du téléchargement
`GET /envelope/item/{id}/download`, et le schéma précis des champs de signature."""
from __future__ import annotations

import hmac
import json
import os
import uuid
from abc import ABC, abstractmethod

import httpx

import domaine

STATUT_DOCUMENSO = {"DRAFT": "draft", "PENDING": "sent", "COMPLETED": "signed",
                    "REJECTED": "declined", "CANCELLED": "cancelled"}


class ProviderErreur(RuntimeError):
    pass


class SignatureProvider(ABC):
    nom = "abstrait"
    reel = False

    @abstractmethod
    def envoyer(self, signature: dict, pdf: bytes) -> dict:
        """Crée l'enveloppe ET l'envoie aux signataires. -> {id_externe, reel, message}."""

    @abstractmethod
    def statut(self, id_externe: str) -> dict:
        """-> {statut: statut interne}"""

    @abstractmethod
    def telecharger_signe(self, id_externe: str) -> bytes:
        """PDF signé (lève ProviderErreur tant que tout le monde n'a pas signé)."""

    @abstractmethod
    def annuler(self, id_externe: str, raison: str = "") -> None: ...

    def verifier_webhook(self, corps: bytes, secret_recu: str | None) -> dict:
        """Secret partagé en clair (méthode de Documenso). PermissionError si le secret n'est pas
        configuré (on refuse plutôt que d'accepter sans vérifier), ValueError si invalide."""
        attendu = os.getenv("DOCUMENSO_WEBHOOK_SECRET", "")
        if not attendu:
            raise PermissionError("secret webhook absent")
        if not secret_recu or not hmac.compare_digest(attendu.encode(), secret_recu.encode()):
            raise ValueError("secret invalide")
        d = json.loads(corps)
        payload = d.get("payload") or {}
        env = payload.get("envelopeId")
        if not d.get("event") or not env:
            raise ValueError("charge invalide")
        # Pas de rejeu protégé côté Documenso : l'empreinte du corps sert de clé de dédoublonnage.
        return {"event": d["event"], "id_externe": str(env), "statut_externe": payload.get("status"),
                "event_id": domaine.empreinte(corps)}


class ProviderSimule(SignatureProvider):
    nom = "simule"
    reel = False

    def envoyer(self, signature, pdf):
        return {"id_externe": "sim-" + uuid.uuid4().hex[:12], "reel": False,
                "message": "SIMULÉ : aucun e-mail n'a été envoyé aux signataires."}

    def statut(self, id_externe):
        return {"statut": "sent"}

    def telecharger_signe(self, id_externe):
        raise ProviderErreur("SIMULÉ : pas de PDF signé réel en mode dry_run.")

    def annuler(self, id_externe, raison=""):
        return None


class ProviderDocumenso(SignatureProvider):
    nom = "documenso"
    reel = True

    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None):
        self._base = base_url.rstrip("/") + "/api/v2"
        self._client = httpx.Client(headers={"Authorization": token}, timeout=60, transport=transport)

    def _req(self, methode: str, chemin: str, **kw) -> httpx.Response:
        try:
            r = self._client.request(methode, self._base + chemin, **kw)
        except httpx.HTTPError as e:
            raise ProviderErreur(f"Documenso injoignable : {type(e).__name__}") from e
        if r.status_code >= 400:
            raise ProviderErreur(f"Documenso a répondu {r.status_code} ({chemin})")
        return r

    def envoyer(self, signature, pdf):
        zones = domaine.positions_signatures(len(signature["signataires"]))
        dernier = max(1, int(signature.get("nb_pages") or 1))
        payload = {"type": "DOCUMENT", "title": signature["titre"], "recipients": [
            {"email": s["email"], "name": s["nom"], "role": "SIGNER", "signingOrder": i + 1,
             "fields": [{"type": "SIGNATURE", "identifier": 0, "page": dernier, **zones[i]}]}
            for i, s in enumerate(signature["signataires"])]}
        r = self._req("POST", "/envelope/create",
                      data={"payload": json.dumps(payload)},
                      files=[("files", (f"{signature['titre'][:60]}.pdf", pdf, "application/pdf"))])
        env = (r.json() or {}).get("id")
        if not env:
            raise ProviderErreur("Documenso : identifiant d'enveloppe absent de la réponse")
        self._req("POST", "/envelope/distribute", json={"envelopeId": env})
        return {"id_externe": env, "reel": True, "message": "Envoyé aux signataires via Documenso."}

    def statut(self, id_externe):
        d = self._req("GET", f"/envelope/{id_externe}").json()
        return {"statut": STATUT_DOCUMENSO.get(d.get("status"), "sent")}

    def telecharger_signe(self, id_externe):
        d = self._req("GET", f"/envelope/{id_externe}").json()
        if d.get("status") != "COMPLETED":
            raise ProviderErreur("Document pas encore signé par tous les signataires.")
        items = d.get("envelopeItems") or []
        if not items:
            raise ProviderErreur("Documenso : aucun fichier dans l'enveloppe")
        r = self._req("GET", f"/envelope/item/{items[0]['id']}/download")
        if not r.content.startswith(b"%PDF"):
            # Format de réponse NON VÉRIFIÉ : on échoue franchement plutôt que d'archiver n'importe quoi.
            raise ProviderErreur("Réponse de téléchargement inattendue (format non vérifié)")
        return r.content

    def annuler(self, id_externe, raison=""):
        self._req("POST", "/envelope/cancel", json={"envelopeId": id_externe, "reason": raison or "Annulé"})


def mode() -> str:
    return "reel" if os.getenv("SIGNATURE_MODE", "dry_run").lower() == "reel" else "dry_run"


def fournisseur() -> SignatureProvider:
    token, url = os.getenv("DOCUMENSO_API_TOKEN", ""), os.getenv("DOCUMENSO_URL", "")
    if mode() == "reel" and token and url:
        return ProviderDocumenso(url, token)
    return ProviderSimule()
