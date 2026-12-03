"""SQLite : demandes de vérification. Le code n'est JAMAIS stocké en clair (HMAC + poivre)."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import time

DB = os.getenv("VERIFICATION_DB", "/data/verification.db")


def _conn() -> sqlite3.Connection:
    d = os.path.dirname(DB)
    if d:
        os.makedirs(d, exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init_db() -> None:
    with _conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        c.execute("""CREATE TABLE IF NOT EXISTS verifications (
            id TEXT PRIMARY KEY, tenant TEXT NOT NULL, canal TEXT NOT NULL, destinataire TEXT NOT NULL,
            objet TEXT NOT NULL, reference TEXT NOT NULL DEFAULT '', empreinte TEXT NOT NULL,
            statut TEXT NOT NULL, essais INTEGER NOT NULL DEFAULT 0, essais_max INTEGER NOT NULL,
            cree_a REAL NOT NULL, expire_a REAL NOT NULL, mode TEXT NOT NULL, envoye INTEGER NOT NULL DEFAULT 0)""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_v_dest ON verifications (tenant, destinataire, cree_a)")


def _poivre() -> bytes:
    """Secret HMAC : `VERIFICATION_PEPPER`, sinon généré UNE fois et conservé en base."""
    env = os.getenv("VERIFICATION_PEPPER", "").strip()
    if env:
        return env.encode()
    with _conn() as c:
        r = c.execute("SELECT v FROM meta WHERE k='poivre'").fetchone()
        if r:
            return r["v"].encode()
        v = secrets.token_hex(32)
        c.execute("INSERT OR IGNORE INTO meta (k, v) VALUES ('poivre', ?)", (v,))
        return c.execute("SELECT v FROM meta WHERE k='poivre'").fetchone()["v"].encode()


def empreinte(id_: str, code: str) -> str:
    return hmac.new(_poivre(), f"{id_}:{code}".encode(), hashlib.sha256).hexdigest()


def creer(tenant: str, canal: str, destinataire: str, objet: str, reference: str, code: str,
          duree_s: int, essais_max: int, mode: str, id_: str | None = None) -> dict:
    id_ = id_ or secrets.token_hex(16)
    now = time.time()
    with _conn() as c:
        c.execute("INSERT INTO verifications (id, tenant, canal, destinataire, objet, reference, "
                  "empreinte, statut, essais_max, cree_a, expire_a, mode) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (id_, tenant, canal, destinataire, objet, reference, empreinte(id_, code),
                   "en_attente", essais_max, now, now + duree_s, mode))
    return lire(tenant, id_)


def lire(tenant: str, id_: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM verifications WHERE id=? AND tenant=?", (id_, tenant)).fetchone()
    return dict(r) if r else None


def marquer_envoye(id_: str, envoye: bool) -> None:
    with _conn() as c:
        c.execute("UPDATE verifications SET envoye=? WHERE id=?", (int(envoye), id_))
        if not envoye:
            c.execute("UPDATE verifications SET statut='echec_envoi' WHERE id=? AND statut='en_attente'", (id_,))


def recentes(tenant: str, destinataire: str, depuis: float) -> list[float]:
    with _conn() as c:
        rows = c.execute("SELECT cree_a FROM verifications WHERE tenant=? AND destinataire=? AND cree_a>=? "
                         "ORDER BY cree_a DESC", (tenant, destinataire, depuis)).fetchall()
    return [r["cree_a"] for r in rows]


def verifier(tenant: str, id_: str, code: str) -> dict:
    """Vérification atomique : un code juste n'est consommé qu'une fois ; les essais sont comptés."""
    now = time.time()
    with _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT * FROM verifications WHERE id=? AND tenant=?", (id_, tenant)).fetchone()
        if not r:
            return {"ok": False, "raison": "introuvable", "restants": 0}
        if r["statut"] == "verifiee":
            return {"ok": False, "raison": "deja_utilise", "restants": 0}
        if r["statut"] != "en_attente":
            return {"ok": False, "raison": r["statut"], "restants": 0}
        if r["expire_a"] <= now:
            c.execute("UPDATE verifications SET statut='expiree' WHERE id=?", (id_,))
            return {"ok": False, "raison": "expire", "restants": 0}
        saisi = (code or "").strip()
        bon = (saisi.isascii() and saisi.isdigit()
               and hmac.compare_digest(empreinte(id_, saisi), r["empreinte"]))
        if bon:
            c.execute("UPDATE verifications SET statut='verifiee' WHERE id=?", (id_,))
            return {"ok": True, "raison": "ok", "restants": r["essais_max"] - r["essais"]}
        essais = r["essais"] + 1
        if essais >= r["essais_max"]:
            c.execute("UPDATE verifications SET essais=?, statut='essais_epuises' WHERE id=?", (essais, id_))
            return {"ok": False, "raison": "essais_epuises", "restants": 0}
        c.execute("UPDATE verifications SET essais=? WHERE id=?", (essais, id_))
        return {"ok": False, "raison": "code_faux", "restants": r["essais_max"] - essais}
