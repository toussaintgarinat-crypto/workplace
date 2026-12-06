"""Fournisseurs de paiement — interface PROVIDER-AGNOSTIQUE.

La brique expose UN rail ; Stripe en est l'implémentation. On garde une couture pour brancher
d'autres prestataires plus tard. Deux fournisseurs :

  • `Mock`   : par défaut, **honnête**. Aucune clé requise, aucun argent ne bouge, tout est
               étiqueté « mock » (jamais de faux encaissement présenté comme réel). Sert la
               démo, les tests et le développement souverain.
  • `Stripe` : réel, **mode test** dès qu'une clé `sk_test_`/`rk_test_` est fournie (LIVE =
               clé `sk_live_` + validation plateforme Stripe + KYC vendeurs = étape externe).
               Connect via **Accounts v2** (S274 ; configuration `recipient`, pas le label legacy
               « Express ») + **destination charges** (`transfer_data.destination` +
               `application_fee_amount` = la commission plateforme). Import `stripe` PARESSEUX :
               le mock et les tests tournent sans le SDK installé.

Le choix se fait comme dans `ecoute/paiement.py` : clé présente ⇒ Stripe, sinon ⇒ mock.
On ne met JAMAIS la clé en clair dans une réponse, un log ou un message d'erreur (cf. règles
de sécurité Stripe).
"""
from __future__ import annotations

import json
import os
import random
import string
import time

import domaine

PUBLIC_URL = os.getenv("PAIEMENTS_PUBLIC_URL", "http://localhost:6020")
# Accounts v2 (S274) : Stripe l'exige pour les nouvelles plateformes Connect. Le compte y répond
# aujourd'hui sous une version `.preview` ; surchargeable sans rebuild si Stripe la fige.
STRIPE_V2_VERSION = os.getenv("STRIPE_V2_VERSION", "2026-09-30.preview")


def _ref(prefixe: str) -> str:
    rand = "".join(random.choices(string.ascii_lowercase + string.digits, k=14))
    return f"{prefixe}_{int(time.time() * 1000)}_{rand}"


def resoudre_cle() -> str | None:
    """Clé secrète/ restreinte Stripe (env). None → mode mock honnête. (On préfère une clé
    RESTREINTE `rk_` à une clé secrète `sk_` — principe du moindre privilège.)"""
    return os.getenv("STRIPE_SECRET_KEY") or None


def cle_publique() -> str | None:
    """Clé PUBLIABLE Stripe (`pk_`) : faite pour être lue par le navigateur (Stripe.js).
    Jamais la clé secrète. None → pas de paiement par carte côté client."""
    return os.getenv("STRIPE_PUBLISHABLE_KEY") or None


def _mask(cle: str) -> str:
    return cle[:7] + "…" + cle[-4:] if len(cle) > 12 else "***"


def etat_config() -> dict:
    """État HONNÊTE de la configuration (jamais la clé en clair). Sert /config et le bandeau UI."""
    cle = resoudre_cle()
    if not cle:
        return {"configure": False, "fournisseur": "mock",
                "message": "Aucune clé Stripe : rail SIMULÉ (mock), aucun mouvement d'argent réel."}
    mode = ("test" if "_test_" in cle else "live" if "_live_" in cle else "inconnu")
    return {"configure": True, "fournisseur": "stripe", "mode": mode, "indice_cle": _mask(cle),
            "webhook_verifie": bool(os.getenv("STRIPE_WEBHOOK_SECRET")),
            "cle_publique": bool(cle_publique()),
            "message": f"Stripe configuré (clé {mode})."}


# ── Fournisseur MOCK (honnête) ───────────────────────────────────
class Mock:
    """Simulation locale. Un compte naît « incomplet » (onboarding à faire) ; l'onboarding mock
    pointe vers une page de la brique qui l'active (aucune vérification KYC réelle, c'est dit).
    Un paiement est simulé « payé » immédiatement (étiqueté mock). Aucun argent ne bouge."""

    nom = "mock"

    def creer_compte(self, infos: dict) -> dict:
        return {"ref_externe": _ref("acct_mock"), "statut": domaine.COMPTE_INCOMPLET}

    def lien_onboarding(self, compte: dict) -> dict:
        # Page interne qui activera le compte au clic (cf. main.py /demo/onboarding).
        return {"url": f"{PUBLIC_URL}/demo/onboarding/{compte['id']}", "mode": "mock"}

    def statut_compte(self, compte: dict) -> dict:
        # En mock, on fait foi de l'état stocké (activé via la page d'onboarding mock).
        statut = compte.get("statut", domaine.COMPTE_INCOMPLET)
        return {"statut": statut, "peut_encaisser": domaine.compte_peut_encaisser(statut)}

    def creer_paiement(self, compte: dict, montant_cents: int, devise: str,
                       commission_cents: int, description: str) -> dict:
        return {"ref_externe": _ref("pi_mock"), "statut": domaine.PAIEMENT_PAYE,
                "mode": "mock",
                "message": "Paiement SIMULÉ (mock) : aucun débit, aucun virement réel."}

    def rembourser(self, paiement: dict, montant_cents: int | None = None) -> dict:
        return {"ref_externe": _ref("re_mock"), "statut": domaine.PAIEMENT_REMBOURSE, "mode": "mock"}

    def statut_paiement(self, paiement: dict) -> str:
        return paiement["statut"]          # le mock est payé d'emblée : rien à relire

    def annuler_paiement(self, paiement: dict) -> None:
        return None

    # ── Empreintes de carte (S279b) : carte enregistrée SANS débit, débitable hors-session ──
    def creer_empreinte(self, compte: dict, description: str) -> dict:
        return {"customer_ref": _ref("cus_mock"), "setup_ref": _ref("seti_mock"),
                "statut": "enregistree", "marque": "mock", "last4": "0000", "mode": "mock",
                "message": "Empreinte SIMULÉE (mock) : aucune carte réelle."}

    def statut_empreinte(self, empreinte: dict) -> dict:
        return {"statut": empreinte["statut"], "marque": empreinte.get("marque"),
                "last4": empreinte.get("last4"), "pm_ref": empreinte.get("pm_ref")}

    def liberer_empreinte(self, empreinte: dict) -> None:
        return None

    def debiter_empreinte(self, compte: dict, empreinte: dict, montant_cents: int, devise: str,
                          commission_cents: int, description: str) -> dict:
        return {"ref_externe": _ref("pi_mock"), "statut": domaine.PAIEMENT_PAYE, "mode": "mock"}


# ── Fournisseur STRIPE (réel, paresseux) ─────────────────────────
class Stripe:
    """Connect réel. Suit les bonnes pratiques Stripe : controller properties (pas le label
    legacy « Express »), onboarding HÉBERGÉ par Stripe (Account Links → aucune PII collectée
    par nous), destination charges + application_fee. Toutes les méthodes chargent le SDK
    paresseusement et n'exposent jamais la clé."""

    nom = "stripe"

    def __init__(self, cle: str):
        import stripe  # paresseux : seul le vrai rail charge le SDK
        self._stripe = stripe
        stripe.api_key = cle                       # API v1 : paiements, remboursements
        # Client dédié à l'API v2 (comptes connectés) : version `.preview` propre à ces appels,
        # sans toucher à la version utilisée pour les paiements v1.
        self._client_v2 = stripe.StripeClient(cle, stripe_version=STRIPE_V2_VERSION)

    # ── Couture API v2 (le SDK 12 n'a pas les helpers `v2.core.accounts` : on passe par
    #    `raw_request`, qui détecte `/v2/` et envoie du JSON). Seule méthode à substituer en test.
    def _v2(self, methode: str, url: str, **params) -> dict:
        r = self._client_v2.raw_request(methode, url, **params)
        # SDK 12 : `StripeResponse` (corps JSON dans `.data`) ; versions plus récentes : objet.
        if hasattr(r, "data") and not hasattr(r, "to_dict"):
            return json.loads(r.data) if isinstance(r.data, (str, bytes)) else dict(r.data)
        return r.to_dict()

    def creer_compte(self, infos: dict) -> dict:
        # Accounts v2 : configuration `recipient` (reçoit les transferts = destination charges),
        # la plateforme assume pertes et frais, le vendeur a un tableau de bord « express ».
        # `contact_email` est OBLIGATOIRE avec `recipient` : celui du vendeur, sinon le contact
        # par défaut de la plateforme (PAIEMENTS_EMAIL_DEFAUT) ; jamais d'adresse inventée.
        email = (infos.get("email") or os.getenv("PAIEMENTS_EMAIL_DEFAUT") or "").strip()
        if not email:
            raise ValueError("email requis : Stripe exige un contact pour un compte connecté "
                             "(renseignez `email` ou PAIEMENTS_EMAIL_DEFAUT).")
        acct = self._v2(
            "post", "/v2/core/accounts",
            display_name=infos.get("nom") or "Vendeur",
            contact_email=email,
            dashboard="express",
            identity={"country": (infos.get("pays") or "FR").lower()},
            defaults={"responsibilities": {"fees_collector": "application",
                                           "losses_collector": "application"}},
            configuration={"recipient": {"capabilities": {
                "stripe_balance": {"stripe_transfers": {"requested": True}}}}},
            metadata={"solution": infos.get("solution", "")},
        )
        return {"ref_externe": acct["id"], "statut": domaine.COMPTE_INCOMPLET}

    def lien_onboarding(self, compte: dict) -> dict:
        lien = self._v2(
            "post", "/v2/core/account_links",
            account=compte["ref_externe"],
            use_case={"type": "account_onboarding", "account_onboarding": {
                "refresh_url": f"{PUBLIC_URL}/comptes-connectes/{compte['id']}/onboarding",
                "return_url": f"{PUBLIC_URL}/comptes-connectes/{compte['id']}",
            }},
        )
        return {"url": lien["url"], "mode": "stripe"}

    def statut_compte(self, compte: dict) -> dict:
        acct = self._v2("get", f"/v2/core/accounts/{compte['ref_externe']}",
                        include=["configuration.recipient"])
        statut = self._statut(acct)
        return {"statut": statut, "peut_encaisser": domaine.compte_peut_encaisser(statut)}

    @staticmethod
    def _statut(acct: dict) -> str:
        """Actif ⇔ la capacité de RECEVOIR des transferts est active (c'est elle qui rend les
        destination charges possibles)."""
        cap = (((acct.get("configuration") or {}).get("recipient") or {})
               .get("capabilities") or {}).get("stripe_balance", {}).get("stripe_transfers", {})
        return domaine.COMPTE_ACTIF if cap.get("status") == "active" else domaine.COMPTE_INCOMPLET

    def creer_paiement(self, compte: dict, montant_cents: int, devise: str,
                       commission_cents: int, description: str) -> dict:
        # Destination charge : la plateforme encaisse, prélève sa commission
        # (application_fee_amount), le reste est transféré au compte connecté du vendeur.
        pi = self._stripe.PaymentIntent.create(
            amount=int(montant_cents), currency=devise.lower(),
            description=description or None,
            application_fee_amount=int(commission_cents),
            transfer_data={"destination": compte["ref_externe"]},
            automatic_payment_methods={"enabled": True},
        )
        statut = domaine.PAIEMENT_PAYE if pi.status == "succeeded" else domaine.PAIEMENT_CREE
        return {"ref_externe": pi.id, "statut": statut, "client_secret": pi.client_secret,
                "cle_publique": cle_publique(), "mode": "stripe"}

    def statut_paiement(self, paiement: dict) -> str:
        """Relit le PaymentIntent chez Stripe (source de vérité, indépendante du webhook) et
        le traduit dans nos états. `succeeded` ⇒ payé ; `canceled` ⇒ échoué ; sinon inchangé."""
        pi = self._stripe.PaymentIntent.retrieve(paiement["ref_externe"])
        if pi.status == "succeeded":
            return domaine.PAIEMENT_PAYE
        if pi.status == "canceled":
            return domaine.PAIEMENT_ECHOUE
        return paiement["statut"]

    def annuler_paiement(self, paiement: dict) -> None:
        """Annule un PaymentIntent jamais confirmé (client parti) : il ne pourra plus être payé."""
        try:
            self._stripe.PaymentIntent.cancel(paiement["ref_externe"])
        except Exception:                    # déjà payé/annulé : rien à faire, l'état se relit
            pass

    def rembourser(self, paiement: dict, montant_cents: int | None = None) -> dict:
        args = {"payment_intent": paiement["ref_externe"], "refund_application_fee": True}
        if montant_cents is not None:      # partiel ; absent = tout le solde
            args["amount"] = int(montant_cents)
        r = self._stripe.Refund.create(**args)
        return {"ref_externe": r.id, "statut": domaine.PAIEMENT_REMBOURSE, "mode": "stripe"}


def _empreinte_stripe(cls_stripe):
    """Méthodes d'empreinte du fournisseur Stripe (greffées ci-dessous, pour garder la classe lisible)."""

    def creer_empreinte(self, compte: dict, description: str) -> dict:
        # Le client Stripe vit sur la PLATEFORME (destination charges) ; le SetupIntent enregistre
        # la carte pour un usage futur hors-session, sans aucun débit.
        cus = self._stripe.Customer.create(description=description or None,
                                           metadata={"compte": compte["id"]})
        si = self._stripe.SetupIntent.create(customer=cus.id, usage="off_session",
                                             payment_method_types=["card"])   # seule une carte se débite hors-session
        return {"customer_ref": cus.id, "setup_ref": si.id, "statut": "cree",
                "client_secret": si.client_secret, "cle_publique": cle_publique(), "mode": "stripe"}

    def statut_empreinte(self, empreinte: dict) -> dict:
        """Relit le SetupIntent chez Stripe (source de vérité) : `succeeded` ⇒ carte enregistrée."""
        si = self._stripe.SetupIntent.retrieve(empreinte["setup_ref"], expand=["payment_method"])
        if si.status == "succeeded" and si.payment_method:
            pm = si.payment_method
            carte = getattr(pm, "card", None)
            return {"statut": "enregistree", "pm_ref": pm.id,
                    "marque": getattr(carte, "brand", None), "last4": getattr(carte, "last4", None)}
        if si.status == "canceled":
            return {"statut": "liberee"}
        return {"statut": empreinte["statut"]}

    def liberer_empreinte(self, empreinte: dict) -> None:
        """Détache la carte du client (RGPD : on ne garde pas une carte dont on n'a plus besoin)."""
        try:
            if empreinte.get("pm_ref"):
                self._stripe.PaymentMethod.detach(empreinte["pm_ref"])
            else:
                self._stripe.SetupIntent.cancel(empreinte["setup_ref"])
        except Exception:                      # déjà détachée/annulée : rien à faire
            pass

    def debiter_empreinte(self, compte: dict, empreinte: dict, montant_cents: int, devise: str,
                          commission_cents: int, description: str) -> dict:
        """Débit HORS-SESSION de la carte enregistrée (destination charge + commission). Un refus
        de la banque ou une authentification exigée ⇒ `echoue` (jamais un faux « payé »)."""
        try:
            pi = self._stripe.PaymentIntent.create(
                amount=int(montant_cents), currency=devise.lower(), description=description or None,
                customer=empreinte["customer_ref"], payment_method=empreinte["pm_ref"],
                off_session=True, confirm=True, application_fee_amount=int(commission_cents),
                transfer_data={"destination": compte["ref_externe"]})
        except self._stripe.CardError as e:
            ref = (getattr(e, "error", None) and getattr(e.error, "payment_intent", None) or {})
            return {"ref_externe": (ref.get("id") if isinstance(ref, dict) else None) or "pi_refuse",
                    "statut": domaine.PAIEMENT_ECHOUE, "mode": "stripe"}
        statut = domaine.PAIEMENT_PAYE if pi.status == "succeeded" else domaine.PAIEMENT_ECHOUE
        if statut == domaine.PAIEMENT_ECHOUE:
            self.annuler_paiement({"ref_externe": pi.id})
        return {"ref_externe": pi.id, "statut": statut, "mode": "stripe"}

    cls_stripe.creer_empreinte, cls_stripe.statut_empreinte = creer_empreinte, statut_empreinte
    cls_stripe.liberer_empreinte, cls_stripe.debiter_empreinte = liberer_empreinte, debiter_empreinte


_empreinte_stripe(Stripe)


def fournisseur():
    """Le fournisseur ACTIF : Stripe si une clé est configurée, sinon le mock honnête."""
    cle = resoudre_cle()
    return Stripe(cle) if cle else Mock()


def verifier_webhook(payload: bytes, signature: str) -> dict:
    """Vérifie la signature Stripe d'un webhook (corps brut) et renvoie l'événement. Lève
    `ValueError('non_configure'|'payload_invalide'|'signature_invalide')`. On ne traite JAMAIS
    un webhook non signé (pas de trou de sécurité)."""
    secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if not secret:
        raise ValueError("non_configure")
    import stripe
    try:
        return stripe.Webhook.construct_event(payload, signature, secret)
    except ValueError:
        raise ValueError("payload_invalide")
    except stripe.SignatureVerificationError:
        raise ValueError("signature_invalide")
