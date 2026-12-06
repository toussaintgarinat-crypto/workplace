"""S281 — intégration aux caisses existantes : règles PURES (aucune I/O réseau/base).

La caisse POUSSE une addition vers le QR de table (clé API par restaurant) et REÇOIT le statut payé
(webhook sortant signé HMAC). Ce module : clés API, signature des webhooks, validation de la charge
utile, garde SSRF des URL de webhook. Format générique JSON — pas de connecteur propriétaire."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
from urllib.parse import urlparse

LIGNES_MAX = 200
TOTAL_MAX_CENTS = 10_000_000          # 100 000 € : au-delà c'est une erreur de saisie, pas une addition
TOLERANCE_SIGNATURE_S = 300            # un webhook plus vieux que 5 min est rejeté côté caisse (rejeu)
BACKOFF_S = (60, 300, 1800, 7200, 43200)   # 1 min, 5 min, 30 min, 2 h, 12 h puis abandon
CONVIVE_DEFAUT = "Addition caisse"


# ── Clés API ─────────────────────────────────────────────────────
def nouvelle_cle() -> tuple[str, str, str]:
    """(clé complète à montrer UNE fois, identifiant public, empreinte à stocker)."""
    ident = secrets.token_hex(6)
    secret = secrets.token_urlsafe(24)
    cle = f"rk_{ident}_{secret}"
    return cle, ident, empreinte(cle)


def empreinte(cle: str) -> str:
    return hashlib.sha256(cle.encode()).hexdigest()


def identifiant_de(cle: str) -> str | None:
    """Identifiant public d'une clé « rk_<id>_<secret> », ou None si le format est faux."""
    p = (cle or "").split("_", 2)
    return p[1] if len(p) == 3 and p[0] == "rk" and len(p[1]) == 12 else None


def cle_valide(cle: str, empreinte_stockee: str) -> bool:
    return hmac.compare_digest(empreinte(cle or ""), empreinte_stockee or "")


# ── Signature des webhooks (style Stripe : horodatée, anti-rejeu) ─
def nouveau_secret_webhook() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def signer(secret: str, corps: str, horodatage: int | None = None) -> str:
    t = int(horodatage if horodatage is not None else time.time())
    v1 = hmac.new(secret.encode(), f"{t}.{corps}".encode(), hashlib.sha256).hexdigest()
    return f"t={t},v1={v1}"


def verifier_signature(secret: str, corps: str, entete: str, maintenant: float | None = None) -> bool:
    """Côté CAISSE (fourni pour la doc et les tests) : signature valide ET récente."""
    try:
        morceaux = dict(p.split("=", 1) for p in entete.split(","))
        t = int(morceaux["t"])
    except (ValueError, KeyError):
        return False
    if abs((maintenant if maintenant is not None else time.time()) - t) > TOLERANCE_SIGNATURE_S:
        return False
    return hmac.compare_digest(morceaux.get("v1", ""), signer(secret, corps, t).split("v1=")[1])


# ── Charge utile d'une addition ──────────────────────────────────
def valider_addition(brut: dict) -> tuple[dict | None, str | None]:
    """(addition normalisée, None) ou (None, raison). Aucune confiance dans la caisse : tout est
    borné, le total est recalculé ICI (jamais pris tel quel)."""
    if not isinstance(brut, dict):
        return None, "Corps JSON attendu."
    ref = str(brut.get("ref") or "").strip()
    if not (1 <= len(ref) <= 80):
        return None, "« ref » (identifiant de l'addition dans la caisse) requis, 80 caractères max."
    table = str(brut.get("table") or "").strip()
    if not (1 <= len(table) <= 20):
        return None, "« table » (numéro de table) requis."
    lignes_brutes = brut.get("lignes")
    if not isinstance(lignes_brutes, list) or not lignes_brutes:
        return None, "« lignes » : au moins une ligne."
    if len(lignes_brutes) > LIGNES_MAX:
        return None, f"Au plus {LIGNES_MAX} lignes."
    lignes, total = [], 0
    for i, l in enumerate(lignes_brutes, 1):
        if not isinstance(l, dict):
            return None, f"Ligne {i} invalide."
        nom = str(l.get("nom") or "").strip()[:120]
        try:
            prix, qte = l.get("prix_cents"), l.get("quantite", 1)
            if isinstance(prix, bool) or isinstance(qte, bool):
                raise ValueError
            prix, qte = int(prix), int(qte)
        except (TypeError, ValueError):
            return None, f"Ligne {i} : prix_cents et quantite doivent être des entiers."
        if not nom or prix < 0 or not (1 <= qte <= 999):
            return None, f"Ligne {i} : nom requis, prix_cents ≥ 0, quantite entre 1 et 999."
        total += prix * qte
        lignes.append({"nom": nom, "prix_cents": prix, "quantite": qte})
    if total <= 0:
        return None, "Le total de l'addition doit être positif."
    if total > TOTAL_MAX_CENTS:
        return None, "Total anormalement élevé : refusé."
    convive = str(brut.get("convive") or CONVIVE_DEFAUT).strip()[:60] or CONVIVE_DEFAUT
    return {"ref": ref, "table": table, "convive": convive, "lignes": lignes, "total_cents": total}, None


def empreinte_contenu(addition: dict) -> str:
    """Empreinte stable du contenu (table, lignes) : dit si un rejeu est IDENTIQUE ou modifié."""
    canon = json.dumps({"t": addition["table"], "c": addition["convive"], "l": addition["lignes"]},
                       sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


# ── Garde SSRF des URL de webhook ────────────────────────────────
def _ip_publique(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    return not (a.is_private or a.is_loopback or a.is_link_local or a.is_reserved
                or a.is_multicast or a.is_unspecified)


def url_webhook_valide(url: str, autoriser_prive: bool = False, resoudre=socket.getaddrinfo) -> str | None:
    """None si l'URL est acceptable, sinon la raison. http(s) seulement, pas d'identifiants dans
    l'URL, et — sauf autorisation explicite (labo) — jamais vers une adresse privée/locale :
    sinon le serveur deviendrait un relais vers le réseau interne. Re-vérifiée à chaque envoi."""
    try:
        u = urlparse(url or "")
    except ValueError:
        return "URL illisible."
    if u.scheme not in ("http", "https") or not u.hostname:
        return "L'URL doit commencer par http:// ou https://."
    if u.username or u.password:
        return "Pas d'identifiants dans l'URL."
    if autoriser_prive:
        return None
    try:
        adresses = {i[4][0] for i in resoudre(u.hostname, u.port or (443 if u.scheme == "https" else 80))}
    except OSError:
        return "Nom de domaine introuvable."
    if not adresses or not all(_ip_publique(a) for a in adresses):
        return "Adresse non publique refusée."
    return None
