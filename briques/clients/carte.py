"""Paiement par carte (Stripe Checkout). Dormant sans ses deux clés.

Le secret de webhook porte son propre nom : chaque adresse de webhook Stripe a le sien, et
`STRIPE_WEBHOOK_SECRET` du .env commun appartient à la brique paiements.
"""
from __future__ import annotations

import hashlib
import os


def secret_webhook() -> str:
    return os.environ.get("CLIENTS_STRIPE_WEBHOOK_SECRET", "")


def configuree() -> bool:
    return bool(os.environ.get("STRIPE_SECRET_KEY") and secret_webhook())


def session(projet: dict, etape: dict, retour: str) -> str:
    """URL de la page de paiement Stripe. Un double clic retombe sur la même session."""
    import stripe  # paresseux (motif paiements) : la brique tourne sans, carte dormante

    s = stripe.checkout.Session.create(
        api_key=os.environ["STRIPE_SECRET_KEY"],
        idempotency_key=hashlib.sha256(f"{etape['facture_id']}|{retour}".encode()).hexdigest(),
        mode="payment",
        payment_method_types=["card"],
        line_items=[{"quantity": 1, "price_data": {
            "currency": "eur", "unit_amount": etape["montant_cents"],
            "product_data": {"name": f"{etape['libelle']} — facture {etape['facture_numero']}"}}}],
        customer_email=projet["devis"].get("email") or None,
        metadata={"projet_id": projet["id"], "rang": str(etape["rang"])},
        success_url=retour,
        cancel_url=retour,
    )
    return s.url
