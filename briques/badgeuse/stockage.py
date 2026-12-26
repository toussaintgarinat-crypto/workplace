"""Stockage de la badgeuse : profils, codes de vérification, badges (téléphones) et passages."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DB_PATH = os.getenv("BADGEUSE_DB", "/data/badgeuse.db")
CODE_VALIDITE_MIN = 10
CODE_ESSAIS_MAX = 5
CONSERVATION_PASSAGES_J = 365


@contextmanager
def _conn():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def _maintenant(decalage: timedelta = timedelta()) -> str:
    return (datetime.now(timezone.utc) + decalage).isoformat()


def _secret() -> bytes:
    return os.getenv("BADGEUSE_SECRET", "dev-badgeuse-secret-NON-SECRET").encode()


def _hacher(valeur: str) -> str:
    return hmac.new(_secret(), valeur.encode(), hashlib.sha256).hexdigest()


def initialiser() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS profils (
            id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, nom TEXT NOT NULL,
            consentement_le TEXT, cree_le TEXT);
        CREATE TABLE IF NOT EXISTS codes (
            email TEXT PRIMARY KEY, nom TEXT NOT NULL, code_hash TEXT NOT NULL,
            expire_le TEXT NOT NULL, essais INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS badges (jeton_hash TEXT PRIMARY KEY, profil_id TEXT NOT NULL, cree_le TEXT);
        CREATE TABLE IF NOT EXISTS passages (
            id TEXT PRIMARY KEY, profil_id TEXT NOT NULL, application TEXT NOT NULL,
            lieu TEXT NOT NULL, repere TEXT, le TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_passages ON passages(profil_id, application, le);
        """)
        _purger(c)


def _purger(c: sqlite3.Connection) -> None:
    c.execute("DELETE FROM passages WHERE le<?", (_maintenant(timedelta(days=-CONSERVATION_PASSAGES_J)),))
    c.execute("DELETE FROM codes WHERE expire_le<?", (_maintenant(),))


def preparer_code(email: str, nom: str) -> str:
    code = f"{secrets.randbelow(1_000_000):06d}"
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO codes (email, nom, code_hash, expire_le, essais) VALUES (?,?,?,?,0)",
                  (email, nom, _hacher(f"{email}:{code}"), _maintenant(timedelta(minutes=CODE_VALIDITE_MIN))))
    return code


def annuler_code(email: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM codes WHERE email=?", (email,))


def verifier_code(email: str, code: str) -> tuple[str, dict] | None:
    """(jeton de badge, profil) si le code est bon. Usage UNIQUE, CODE_ESSAIS_MAX essais."""
    with _conn() as c:
        # La ligne est verrouillée en écriture AVANT lecture : deux vérifications ne passent pas.
        if not c.execute("UPDATE codes SET essais=essais+1 WHERE email=? AND essais<? AND expire_le>?",
                         (email, CODE_ESSAIS_MAX, _maintenant())).rowcount:
            return None
        r = c.execute("SELECT * FROM codes WHERE email=?", (email,)).fetchone()
        if not hmac.compare_digest(r["code_hash"], _hacher(f"{email}:{code.strip()}")):
            return None
        c.execute("DELETE FROM codes WHERE email=?", (email,))
        c.execute("INSERT INTO profils (id, email, nom, consentement_le, cree_le) VALUES (?,?,?,?,?) "
                  "ON CONFLICT(email) DO UPDATE SET nom=excluded.nom",
                  (uuid.uuid4().hex, email, r["nom"], _maintenant(), _maintenant()))
        p = c.execute("SELECT id, nom, email FROM profils WHERE email=?", (email,)).fetchone()
        jeton = secrets.token_urlsafe(32)
        c.execute("INSERT INTO badges (jeton_hash, profil_id, cree_le) VALUES (?,?,?)",
                  (_hacher(jeton), p["id"], _maintenant()))
    return jeton, dict(p)


def profil_du_badge(jeton: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT p.id, p.nom, p.email FROM badges b JOIN profils p ON p.id=b.profil_id "
                      "WHERE b.jeton_hash=?", (_hacher(jeton),)).fetchone()
    return dict(r) if r else None


def noter_passage(profil_id: str, application: str, lieu: str, repere: str) -> None:
    with _conn() as c:
        _purger(c)
        c.execute("INSERT INTO passages (id, profil_id, application, lieu, repere, le) VALUES (?,?,?,?,?,?)",
                  (uuid.uuid4().hex, profil_id, application, lieu, repere, _maintenant()))


def passages(profil_id: str, application: str) -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT lieu, repere, le FROM passages WHERE profil_id=? AND application=? ORDER BY le DESC LIMIT 200",
            (profil_id, application))]


def revoquer_badge(jeton: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM badges WHERE jeton_hash=?", (_hacher(jeton),))


def effacer_profil(profil_id: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM codes WHERE email IN (SELECT email FROM profils WHERE id=?)", (profil_id,))
        for table in ("passages", "badges"):
            c.execute(f"DELETE FROM {table} WHERE profil_id=?", (profil_id,))
        c.execute("DELETE FROM profils WHERE id=?", (profil_id,))
