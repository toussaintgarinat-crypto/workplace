"""Déclencheurs entrants (idée reprise d'OpenMausBot : webhook + secret affiché une seule fois).

Un système externe (CI, formulaire, capteur, Zapier…) fait `POST /declencheurs/{id}/recevoir`
avec `Authorization: Bearer <secret>`. Le Cœur crée un rappel proactif (🔔) chez le
propriétaire du déclencheur et le pousse sur ses messageries.

Garde-fous :
- le secret n'est stocké que sous forme de hash SHA-256 ; il n'est montré qu'à la création ;
- comparaison en temps constant ; identifiant inconnu et mauvais secret → même 401 ;
- le contenu reçu est une DONNÉE : tronqué, jamais exécuté, jamais confié au LLM ici ;
- idempotence par `X-Event-Id` (rejeu = ignoré) ; limite de débit par déclencheur.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path

DB = os.getenv("DECLENCHEURS_DB", "/data/declencheurs.db")
MAX_CORPS = 2000          # caractères conservés du contenu reçu
LIMITE_PAR_MIN = 30       # réceptions acceptées par minute et par déclencheur
_fenetres: dict[str, deque] = defaultdict(deque)


def _conn() -> sqlite3.Connection:
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def init_db() -> None:
    with _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS declencheurs (
            id TEXT PRIMARY KEY, utilisateur TEXT NOT NULL, nom TEXT NOT NULL,
            secret_hash TEXT NOT NULL, cree TEXT NOT NULL,
            derniere TEXT, nb INTEGER NOT NULL DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS evenements (
            declencheur TEXT NOT NULL, evt TEXT NOT NULL, PRIMARY KEY (declencheur, evt))""")


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def creer(utilisateur: str, nom: str) -> dict:
    """Crée un déclencheur. Le secret en clair n'est renvoyé QUE ici."""
    init_db()
    secret = secrets.token_urlsafe(32)
    did = uuid.uuid4().hex
    with _conn() as c:
        c.execute("INSERT INTO declencheurs (id, utilisateur, nom, secret_hash, cree) VALUES (?,?,?,?,?)",
                  (did, utilisateur, nom.strip()[:80], _hash(secret), datetime.utcnow().isoformat()))
    return {"id": did, "nom": nom.strip()[:80], "secret": secret}


def lister(utilisateur: str) -> list[dict]:
    init_db()
    with _conn() as c:
        rows = c.execute("SELECT id, nom, cree, derniere, nb FROM declencheurs WHERE utilisateur = ? "
                         "ORDER BY cree DESC", (utilisateur,)).fetchall()
    return [dict(r) for r in rows]


def supprimer(utilisateur: str, did: str) -> bool:
    init_db()
    with _conn() as c:
        n = c.execute("DELETE FROM declencheurs WHERE id = ? AND utilisateur = ?", (did, utilisateur)).rowcount
        c.execute("DELETE FROM evenements WHERE declencheur = ?", (did,)) if n else None
    _fenetres.pop(did, None)
    return n > 0


def authentifier(did: str, secret: str | None) -> dict | None:
    """Renvoie le déclencheur si le secret est bon, sinon None (inconnu ≡ mauvais secret)."""
    init_db()
    with _conn() as c:
        row = c.execute("SELECT * FROM declencheurs WHERE id = ?", (did,)).fetchone()
    attendu = row["secret_hash"] if row else _hash("x")   # même coût dans les deux cas
    ok = hmac.compare_digest(_hash(secret or ""), attendu)
    return dict(row) if (row and ok) else None


def limite_atteinte(did: str, maintenant: float | None = None) -> bool:
    t = maintenant if maintenant is not None else time.monotonic()
    f = _fenetres[did]
    while f and t - f[0] > 60:
        f.popleft()
    if len(f) >= LIMITE_PAR_MIN:
        return True
    f.append(t)
    return False


def deja_vu(did: str, evt: str | None) -> bool:
    """Vrai si cet identifiant d'évènement a déjà été traité (et l'enregistre sinon)."""
    if not evt:
        return False
    with _conn() as c:
        try:
            c.execute("INSERT INTO evenements (declencheur, evt) VALUES (?,?)", (did, evt[:128]))
        except sqlite3.IntegrityError:
            return True
    return False


def noter_reception(did: str) -> None:
    with _conn() as c:
        c.execute("UPDATE declencheurs SET nb = nb + 1, derniere = ? WHERE id = ?",
                  (datetime.utcnow().isoformat(), did))


def texte_recu(corps: bytes) -> str:
    return corps.decode("utf-8", "replace").strip()[:MAX_CORPS]
