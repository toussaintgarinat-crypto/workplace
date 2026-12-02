"""Fournisseurs de recommandé : interface abstraite + simulé (défaut) + La Poste (squelette).

Le réel n'est JAMAIS activé par détection silencieuse : il faut COURRIER_MODE=prod ET une clé
LAPOSTE_API_KEY. L'API La Poste (Solutions Business, « API Lettre recommandée ») n'a pas de doc
publique : `ProviderLaPoste` lève NotImplementedError tant que la doc contractuelle n'est pas
intégrée — mieux vaut un échec franc qu'un envoi deviné."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
from abc import ABC, abstractmethod


class RegisteredMailProvider(ABC):
    nom: str = "abstrait"
    reel: bool = False

    @abstractmethod
    def prepare_preview(self, courrier: dict, nb_pages: int) -> dict:
        """Contrôle + estimation de coût, SANS rien envoyer. -> {ok, cout_estime_cents, avertissements}"""

    @abstractmethod
    def send_letter(self, courrier: dict, pdf: bytes, cle_idem: str) -> dict:
        """-> {id_prestataire, cout_reel_cents, reel, message}. Doit être idempotent côté prestataire."""

    @abstractmethod
    def get_status(self, id_prestataire: str) -> dict:
        """-> {statut_postal: printed|in_transit|delivered|returned|None}"""

    @abstractmethod
    def handle_webhook(self, corps: bytes, signature: str | None) -> dict:
        """Vérifie la signature ; -> {event_id, id_prestataire, statut_postal}. Lève ValueError."""


class ProviderSimule(RegisteredMailProvider):
    nom = "simule"
    reel = False

    def prepare_preview(self, courrier, nb_pages):
        import domaine
        return {"ok": True, "cout_estime_cents": domaine.estimer_cout_cents(nb_pages),
                "avertissements": ["SIMULÉ : estimation indicative, aucun tarif réel."]}

    def send_letter(self, courrier, pdf, cle_idem):
        import domaine
        return {"id_prestataire": "sim-" + uuid.uuid4().hex[:12],
                "cout_reel_cents": courrier.get("cout_estime_cents") or domaine.estimer_cout_cents(1),
                "reel": False,
                "message": "SIMULÉ : aucun courrier n'a été imprimé ni posté."}

    def get_status(self, id_prestataire):
        return {"statut_postal": None}

    def handle_webhook(self, corps, signature):
        secret = os.getenv("COURRIER_WEBHOOK_SECRET", "")
        if not secret:
            raise PermissionError("secret webhook absent")
        attendu = hmac.new(secret.encode(), corps, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(attendu, signature):
            raise ValueError("signature invalide")
        d = json.loads(corps)
        return {"event_id": str(d["event_id"]), "id_prestataire": str(d["id_prestataire"]),
                "statut_postal": d.get("statut_postal")}


class ProviderLaPoste(ProviderSimule):
    nom = "laposte"
    reel = True

    def __init__(self, cle: str):
        self._cle = cle

    def _attente_doc(self):
        raise NotImplementedError(
            "Adaptateur La Poste non implémenté : documentation API fournie après contrat "
            "La Poste Solutions Business. Voir docs/decisions/ (courrier-recommande).")

    def send_letter(self, courrier, pdf, cle_idem):
        self._attente_doc()

    def get_status(self, id_prestataire):
        self._attente_doc()


def mode() -> str:
    return "prod" if os.getenv("COURRIER_MODE", "dry_run").lower() == "prod" else "dry_run"


def fournisseur() -> RegisteredMailProvider:
    cle = os.getenv("LAPOSTE_API_KEY", "")
    if mode() == "prod" and cle:
        return ProviderLaPoste(cle)
    return ProviderSimule()
