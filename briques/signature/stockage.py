"""SQLite de la brique : historique complet + journal append-only + événements webhook vus."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid

import domaine

DB = os.getenv("SIGNATURE_DB", "/data/signature.db")
_verrou = threading.Lock()


def _co() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _verrou, _co() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS signatures(
          id TEXT PRIMARY KEY, tenant TEXT NOT NULL, cle_idem TEXT NOT NULL,
          statut TEXT NOT NULL, titre TEXT NOT NULL, signataires TEXT NOT NULL,
          reference_dossier TEXT NOT NULL DEFAULT '', nb_pages INTEGER,
          fournisseur TEXT, id_externe TEXT, reel INTEGER NOT NULL DEFAULT 0,
          empreinte_pdf TEXT, pdf_cle TEXT, signe_cle TEXT, empreinte_signe TEXT,
          erreur TEXT, cree_le REAL, maj_le REAL, envoye_le REAL, termine_le REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS ux_idem ON signatures(tenant, cle_idem);
        CREATE TABLE IF NOT EXISTS journal(
          n INTEGER PRIMARY KEY AUTOINCREMENT, signature_id TEXT, de TEXT, vers TEXT,
          detail TEXT, le REAL);
        CREATE TABLE IF NOT EXISTS evenements(id TEXT PRIMARY KEY, le REAL);
        """)


init()


def _ligne(r):
    if r is None:
        return None
    d = dict(r)
    d["signataires"] = json.loads(d["signataires"])
    d["reel"] = bool(d["reel"])
    return d


def creer(tenant, cle_idem, titre, signataires, reference, nb_pages, empreinte_pdf) -> tuple[dict, bool]:
    """(signature, cree). Idempotent : même clé => l'existante, cree=False."""
    with _verrou, _co() as c:
        ex = c.execute("SELECT * FROM signatures WHERE tenant=? AND cle_idem=?",
                       (tenant, cle_idem)).fetchone()
        if ex:
            return _ligne(ex), False
        sid = uuid.uuid4().hex[:16]
        now = time.time()
        c.execute("INSERT INTO signatures(id,tenant,cle_idem,statut,titre,signataires,"
                  "reference_dossier,nb_pages,empreinte_pdf,cree_le,maj_le) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (sid, tenant, cle_idem, "draft", titre, json.dumps(signataires), reference,
                   nb_pages, empreinte_pdf, now, now))
        c.execute("INSERT INTO journal(signature_id,de,vers,detail,le) VALUES(?,?,?,?,?)",
                  (sid, None, "draft", "", now))
        return _ligne(c.execute("SELECT * FROM signatures WHERE id=?", (sid,)).fetchone()), True


def lire(tenant, sid):
    with _co() as c:
        return _ligne(c.execute("SELECT * FROM signatures WHERE id=? AND tenant=?",
                                (sid, tenant)).fetchone())


def lire_par_externe(id_externe):
    with _co() as c:
        return _ligne(c.execute("SELECT * FROM signatures WHERE id_externe=?", (id_externe,)).fetchone())


def lister(tenant, limite=50):
    with _co() as c:
        return [_ligne(r) for r in c.execute(
            "SELECT * FROM signatures WHERE tenant=? ORDER BY cree_le DESC LIMIT ?", (tenant, limite))]


def journal(sid):
    with _co() as c:
        return [dict(r) for r in c.execute(
            "SELECT de,vers,detail,le FROM journal WHERE signature_id=? ORDER BY n", (sid,))]


def ajouter_journal(sid, detail) -> None:
    with _verrou, _co() as c:
        c.execute("INSERT INTO journal(signature_id,de,vers,detail,le) VALUES(?,?,?,?,?)",
                  (sid, None, None, detail, time.time()))


def transitionner(sid, de, vers, detail="", **champs) -> bool:
    """Transition ATOMIQUE (compare-and-set sur le statut) : False si l'état a changé entre-temps."""
    domaine.verifier_transition(de, vers)
    sets = ["statut=?", "maj_le=?"]
    vals = [vers, time.time()]
    if vers in domaine.TERMINAUX:
        sets.append("termine_le=?")
        vals.append(time.time())
    for k, v in champs.items():
        sets.append(f"{k}=?")
        vals.append(v)
    vals += [sid, de]
    with _verrou, _co() as c:
        cur = c.execute(f"UPDATE signatures SET {', '.join(sets)} WHERE id=? AND statut=?", vals)
        if cur.rowcount != 1:
            return False
        c.execute("INSERT INTO journal(signature_id,de,vers,detail,le) VALUES(?,?,?,?,?)",
                  (sid, de, vers, detail, time.time()))
        return True


def maj_champs(sid, **champs) -> None:
    sets = ", ".join(f"{k}=?" for k in champs) + ", maj_le=?"
    with _verrou, _co() as c:
        c.execute(f"UPDATE signatures SET {sets} WHERE id=?", [*champs.values(), time.time(), sid])


def evenement_deja_vu(event_id) -> bool:
    """Marque l'événement ; True s'il avait déjà été traité (déduplication webhook)."""
    with _verrou, _co() as c:
        try:
            c.execute("INSERT INTO evenements(id,le) VALUES(?,?)", (event_id, time.time()))
            return False
        except sqlite3.IntegrityError:
            return True
