"""Client du RAIL de paiement — branche l'encaissement en ligne du restaurant sur la brique
« paiements » 6020 (Stripe Connect multi-tenant, S166). Le SPLIT/addition partagée reste ICI
(la brique restaurant tient le « qui doit quoi ») ; c'est le rail qui tient l'argent.

Repli HONNÊTE, principe cardinal : si le rail n'est pas configuré (URL + clé tenant) ou s'il
est injoignable/refuse, l'appelant retombe sur le paiement mock local — jamais de faux
encaissement présenté comme réel. Config par variables d'environnement :

  • PAIEMENTS_URL       : base de la brique paiements (ex. http://host.docker.internal:6020) ;
  • PAIEMENTS_API_KEY   : clé API du restaurant AUPRÈS du rail (son tenant, isolé des autres) ;
  • RESTAURANT_COMMISSION_BPS : commission plateforme des encaissements en ligne (défaut 0).
"""
from __future__ import annotations

import os

import httpx

_TIMEOUT = 10.0


def _base() -> str | None:
    url = os.getenv("PAIEMENTS_URL")
    return url.rstrip("/") if url else None


def _cle() -> str | None:
    return os.getenv("PAIEMENTS_API_KEY") or None


def configure() -> bool:
    """Le rail n'est utilisable que si son URL ET la clé tenant du restaurant sont présentes."""
    return bool(_base() and _cle())


def commission_bps() -> int:
    try:
        return max(0, int(os.getenv("RESTAURANT_COMMISSION_BPS", "0")))
    except ValueError:
        return 0


def frais_stripe_estimes() -> tuple[int, int]:
    """(points de base, fixe en centimes) des frais de traitement carte, ESTIMÉS (S278)."""
    try:
        return (max(0, int(os.getenv("RESTAURANT_STRIPE_BPS", "150"))),
                max(0, int(os.getenv("RESTAURANT_STRIPE_FIXE_CENTS", "25"))))
    except ValueError:
        return 150, 25


def stripe_a_charge_restaurant() -> bool:
    """Qui supporte les frais carte ? Par défaut la plateforme (fees_collector=application)."""
    return os.getenv("RESTAURANT_FRAIS_STRIPE_A_CHARGE", "plateforme").strip().lower() == "restaurant"


def _entetes() -> dict:
    return {"X-API-Key": _cle() or ""}


def creer_compte(nom: str) -> dict:
    """Crée un compte connecté vendeur dans le rail et son lien d'onboarding hébergé.
    Renvoie {compte_id, statut, onboarding_url}. Lève httpx.HTTPError si le rail échoue."""
    base = _base()
    with httpx.Client(timeout=_TIMEOUT) as cl:
        r = cl.post(f"{base}/comptes-connectes", headers=_entetes(), json={"nom": nom})
        r.raise_for_status()
        compte = r.json()
        lien = cl.post(f"{base}/comptes-connectes/{compte['id']}/onboarding", headers=_entetes())
        lien.raise_for_status()
    return {"compte_id": compte["id"], "statut": compte["statut"],
            "onboarding_url": lien.json().get("url")}


def statut_compte(compte_id: str) -> dict | None:
    """État d'un compte connecté (peut-il encaisser ?), ou None si rail injoignable/introuvable."""
    base = _base()
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.get(f"{base}/comptes-connectes/{compte_id}", headers=_entetes())
        if r.status_code != 200:
            return None
        d = r.json()
        return {"statut": d.get("statut"), "peut_encaisser": bool(d.get("peut_encaisser"))}
    except httpx.HTTPError:
        return None


def encaisser(compte_id: str, montant_cents: int, description: str = "") -> dict:
    """Ouvre un paiement dans le rail, vers le compte connecté du restaurant, en prélevant la
    commission plateforme. Renvoie le paiement du rail : en MOCK il est déjà `paye` ; en STRIPE
    il est `cree` avec un `client_secret` (+ `cle_publique`) — l'argent ne bouge QU'APRÈS la
    confirmation par la carte du client (Stripe.js), que l'appelant relit via `lire_paiement`.
    Lève ValueError (refus du rail) ou httpx.HTTPError (injoignable) → repli mock."""
    base = _base()
    with httpx.Client(timeout=_TIMEOUT) as cl:
        r = cl.post(f"{base}/paiements", headers=_entetes(), json={
            "compte_connecte_id": compte_id, "montant_cents": int(montant_cents),
            "commission_bps": commission_bps(), "description": description})
    if r.status_code >= 400:
        raise ValueError(f"rail a refusé l'encaissement ({r.status_code})")
    return r.json()


def est_paye(paiement: dict | None) -> bool:
    return bool(paiement) and paiement.get("statut") == "paye"


def lire_paiement(paiement_id: str) -> dict | None:
    """État d'un paiement du rail (relu chez le prestataire côté rail), ou None si le rail est
    injoignable / ne le connaît pas. None n'est JAMAIS un « payé » : l'appelant réessaie."""
    base = _base()
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.get(f"{base}/paiements/{paiement_id}", headers=_entetes())
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def annuler_paiement(paiement_id: str) -> dict | None:
    """Abandonne un paiement jamais encaissé (client parti). Renvoie son état final (un
    paiement déjà payé reste `paye`) ou None si le rail est injoignable."""
    base = _base()
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.post(f"{base}/paiements/{paiement_id}/annuler", headers=_entetes())
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def rembourser(paiement_id: str, montant_cents: int | None = None) -> bool:
    """Rembourse un paiement payé (ex. la commande ne peut plus être honorée). Sans montant :
    tout le solde ; avec `montant_cents` : remboursement PARTIEL (S277). True si fait."""
    base = _base()
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.post(f"{base}/paiements/{paiement_id}/rembourser", headers=_entetes(),
                        json={"montant_cents": int(montant_cents)} if montant_cents else None)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


# ── Empreintes de carte (S279b) ──────────────────────────────────
def creer_empreinte(compte_id: str, description: str = "") -> dict:
    """Ouvre une empreinte de carte (SetupIntent : aucun débit). Lève ValueError/httpx.HTTPError."""
    base = _base()
    with httpx.Client(timeout=_TIMEOUT) as cl:
        r = cl.post(f"{base}/empreintes", headers=_entetes(),
                    json={"compte_connecte_id": compte_id, "description": description})
    if r.status_code >= 400:
        raise ValueError(f"rail a refusé l'empreinte ({r.status_code})")
    return r.json()


def lire_empreinte(empreinte_id: str) -> dict | None:
    """État relu côté rail, ou None si injoignable. None n'est JAMAIS « enregistrée »."""
    base = _base()
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.get(f"{base}/empreintes/{empreinte_id}", headers=_entetes())
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def debiter_empreinte(empreinte_id: str, montant_cents: int, description: str = "") -> dict | None:
    """Débite la carte enregistrée (pénalité) avec la commission plateforme. Renvoie le paiement
    du rail si payé ; None si refusé/injoignable (rien n'a été débité sauf preuve contraire)."""
    base = _base()
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.post(f"{base}/empreintes/{empreinte_id}/debiter", headers=_entetes(), json={
                "montant_cents": int(montant_cents), "commission_bps": commission_bps(),
                "description": description})
        return r.json() if r.status_code == 201 else None
    except (httpx.HTTPError, ValueError):
        return None


def liberer_empreinte(empreinte_id: str) -> bool:
    """Détache la carte (RGPD), au mieux : True si fait."""
    base = _base()
    try:
        with httpx.Client(timeout=_TIMEOUT) as cl:
            r = cl.post(f"{base}/empreintes/{empreinte_id}/liberer", headers=_entetes())
        return r.status_code == 200
    except httpx.HTTPError:
        return False
