"""SQLite : dossiers de prospects analysés. AUCUNE donnée de contact (nom, société, e-mail) n'est
stockée ici : elles restent dans la base du site (D1), référencées par `source_id`."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid

DB = os.getenv("PROSPECTS_DB", "/data/prospects.db")
STATUTS_VALIDABLES = ("analyse", "manuel", "a_traiter_a_la_main")


def _conn() -> sqlite3.Connection:
    d = os.path.dirname(DB)
    if d:
        os.makedirs(d, exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init_db() -> None:
    with _conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS meta (tenant TEXT NOT NULL, k TEXT NOT NULL, v TEXT, PRIMARY KEY (tenant, k))")
        c.execute("""CREATE TABLE IF NOT EXISTS dossiers (
            id TEXT PRIMARY KEY, tenant TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
            statut TEXT NOT NULL, raison TEXT NOT NULL DEFAULT '', resume TEXT NOT NULL DEFAULT '',
            reponses TEXT NOT NULL, inconnus TEXT NOT NULL, questions TEXT NOT NULL,
            brouillon_mail TEXT NOT NULL DEFAULT '', modele TEXT NOT NULL DEFAULT '',
            remplacements INTEGER NOT NULL DEFAULT 0, cree_a REAL NOT NULL, maj_a REAL NOT NULL,
            motif_validation TEXT, note_validation TEXT, valide_a REAL,
            UNIQUE (tenant, source, source_id))""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_d_statut ON dossiers (tenant, statut, cree_a)")


def _vue(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    return {"id": r["id"], "source": r["source"], "source_id": r["source_id"], "statut": r["statut"],
            "raison": r["raison"], "resume": r["resume"], "reponses": json.loads(r["reponses"]),
            "inconnus": json.loads(r["inconnus"]), "questions": json.loads(r["questions"]),
            "brouillon_mail": r["brouillon_mail"], "modele": r["modele"], "remplacements": r["remplacements"],
            "cree_a": r["cree_a"], "maj_a": r["maj_a"], "motif_validation": r["motif_validation"],
            "note_validation": r["note_validation"], "valide_a": r["valide_a"]}


def trouver_source(tenant: str, source: str, source_id: str) -> dict | None:
    with _conn() as c:
        return _vue(c.execute("SELECT * FROM dossiers WHERE tenant=? AND source=? AND source_id=?",
                              (tenant, source, source_id)).fetchone())


def enregistrer(tenant: str, source: str, source_id: str, d: dict) -> dict:
    """Crée le dossier, ou le REMPLACE si la demande a déjà été analysée (ré-analyse explicite)."""
    now = time.time()
    existant = trouver_source(tenant, source, source_id)
    did = existant["id"] if existant else uuid.uuid4().hex
    with _conn() as c:
        c.execute("""INSERT INTO dossiers (id, tenant, source, source_id, statut, raison, resume, reponses, inconnus,
                       questions, brouillon_mail, modele, remplacements, cree_a, maj_a)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(tenant, source, source_id) DO UPDATE SET statut=excluded.statut,
                       raison=excluded.raison, resume=excluded.resume, reponses=excluded.reponses,
                       inconnus=excluded.inconnus, questions=excluded.questions,
                       brouillon_mail=excluded.brouillon_mail, modele=excluded.modele,
                       remplacements=excluded.remplacements, maj_a=excluded.maj_a,
                       motif_validation=NULL, note_validation=NULL, valide_a=NULL""",
                  (did, tenant, source, source_id, d["statut"], d["raison"], d["resume"],
                   json.dumps(d["reponses"], ensure_ascii=False), json.dumps(d["inconnus"]),
                   json.dumps(d["questions"], ensure_ascii=False), d["brouillon_mail"], d["modele"],
                   d["remplacements"], now, now))
    return lire(tenant, did)


def lire(tenant: str, did: str) -> dict | None:
    with _conn() as c:
        return _vue(c.execute("SELECT * FROM dossiers WHERE tenant=? AND id=?", (tenant, did)).fetchone())


def lister(tenant: str, statut: str | None = None, limite: int = 50) -> list[dict]:
    q, p = "SELECT * FROM dossiers WHERE tenant=?", [tenant]
    if statut:
        q += " AND statut=?"
        p.append(statut)
    q += " ORDER BY cree_a DESC LIMIT ?"
    p.append(max(1, min(limite, 200)))
    with _conn() as c:
        return [_vue(r) for r in c.execute(q, p).fetchall()]


def valider(tenant: str, did: str, motif: str, note: str) -> dict | None:
    """Porte « prise en charge » : seul un dossier encore validable passe à `valide`. None si refusé."""
    with _conn() as c:
        cur = c.execute(
            f"UPDATE dossiers SET statut='valide', motif_validation=?, note_validation=?, valide_a=?, maj_a=? "
            f"WHERE tenant=? AND id=? AND statut IN ({','.join('?' * len(STATUTS_VALIDABLES))})",
            (motif, note[:300], time.time(), time.time(), tenant, did, *STATUTS_VALIDABLES))
        if cur.rowcount == 0:
            return None
    return lire(tenant, did)


def meta_lire(tenant: str, k: str, defaut: str = "") -> str:
    with _conn() as c:
        r = c.execute("SELECT v FROM meta WHERE tenant=? AND k=?", (tenant, k)).fetchone()
    return r["v"] if r else defaut


def meta_ecrire(tenant: str, k: str, v: str) -> None:
    with _conn() as c:
        c.execute("INSERT INTO meta (tenant, k, v) VALUES (?,?,?) ON CONFLICT(tenant, k) DO UPDATE SET v=excluded.v",
                  (tenant, k, v))


def lister_source(tenant: str, source: str) -> list[tuple[str, str]]:
    """[(id du dossier, source_id)] de toutes les demandes d'une source (pour l'effacement)."""
    with _conn() as c:
        return [(r["id"], r["source_id"]) for r in c.execute(
            "SELECT id, source_id FROM dossiers WHERE tenant=? AND source=?", (tenant, source)).fetchall()]


def supprimer(tenant: str, did: str) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM dossiers WHERE tenant=? AND id=?", (tenant, did)).rowcount > 0
