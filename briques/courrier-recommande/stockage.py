"""SQLite de la brique : historique complet + journal append-only des transitions."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid

import domaine

DB = os.getenv("COURRIER_DB", "/data/courrier.db")
_verrou = threading.Lock()


def _co() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _verrou, _co() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS courriers(
          id TEXT PRIMARY KEY, tenant TEXT NOT NULL, cle_idem TEXT NOT NULL,
          statut TEXT NOT NULL, statut_postal TEXT,
          expediteur TEXT NOT NULL, destinataire TEXT NOT NULL,
          objet TEXT NOT NULL, corps TEXT NOT NULL, reference_dossier TEXT NOT NULL DEFAULT '',
          cout_estime_cents INTEGER, cout_reel_cents INTEGER,
          fournisseur TEXT, id_prestataire TEXT, reel INTEGER NOT NULL DEFAULT 0,
          empreinte_pdf TEXT, pdf_cle TEXT, preuve_depot_cle TEXT, scan_ar_cle TEXT,
          erreur TEXT, cree_le REAL, maj_le REAL, envoye_le REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS ux_idem ON courriers(tenant, cle_idem);
        CREATE TABLE IF NOT EXISTS journal(
          n INTEGER PRIMARY KEY AUTOINCREMENT, courrier_id TEXT, de TEXT, vers TEXT,
          detail TEXT, le REAL);
        CREATE TABLE IF NOT EXISTS evenements(id TEXT PRIMARY KEY, le REAL);
        """)


init()


def _ligne(r):
    if r is None:
        return None
    d = dict(r)
    d["expediteur"] = json.loads(d["expediteur"])
    d["destinataire"] = json.loads(d["destinataire"])
    d["reel"] = bool(d["reel"])
    return d


def creer(tenant, cle_idem, expediteur, destinataire, objet, corps, reference) -> tuple[dict, bool]:
    """Retourne (courrier, cree). Idempotent : même clé => courrier existant, cree=False."""
    with _verrou, _co() as c:
        ex = c.execute("SELECT * FROM courriers WHERE tenant=? AND cle_idem=?",
                       (tenant, cle_idem)).fetchone()
        if ex:
            return _ligne(ex), False
        cid = uuid.uuid4().hex[:16]
        now = time.time()
        c.execute("INSERT INTO courriers(id,tenant,cle_idem,statut,expediteur,destinataire,objet,"
                  "corps,reference_dossier,cree_le,maj_le) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, tenant, cle_idem, "draft", json.dumps(expediteur), json.dumps(destinataire),
                   objet, corps, reference, now, now))
        c.execute("INSERT INTO journal(courrier_id,de,vers,detail,le) VALUES(?,?,?,?,?)",
                  (cid, None, "draft", "", now))
        return _ligne(c.execute("SELECT * FROM courriers WHERE id=?", (cid,)).fetchone()), True


def lire(tenant, cid):
    with _co() as c:
        return _ligne(c.execute("SELECT * FROM courriers WHERE id=? AND tenant=?",
                                (cid, tenant)).fetchone())


def lire_par_prestataire(id_prestataire):
    with _co() as c:
        return _ligne(c.execute("SELECT * FROM courriers WHERE id_prestataire=?",
                                (id_prestataire,)).fetchone())


def lister(tenant, limite=50):
    with _co() as c:
        return [_ligne(r) for r in c.execute(
            "SELECT * FROM courriers WHERE tenant=? ORDER BY cree_le DESC LIMIT ?",
            (tenant, limite))]


def journal(cid):
    with _co() as c:
        return [dict(r) for r in c.execute(
            "SELECT de,vers,detail,le FROM journal WHERE courrier_id=? ORDER BY n", (cid,))]


def transitionner(cid, de, vers, detail="", **champs) -> bool:
    """Transition ATOMIQUE (compare-and-set sur le statut). False si l'état a changé entre-temps
    — c'est ce qui empêche un double envoi concurrent."""
    domaine.verifier_transition(de, vers)
    sets = ["statut=?", "maj_le=?"]
    vals = [vers, time.time()]
    for k, v in champs.items():
        sets.append(f"{k}=?")
        vals.append(v)
    vals += [cid, de]
    with _verrou, _co() as c:
        cur = c.execute(f"UPDATE courriers SET {', '.join(sets)} WHERE id=? AND statut=?", vals)
        if cur.rowcount != 1:
            return False
        c.execute("INSERT INTO journal(courrier_id,de,vers,detail,le) VALUES(?,?,?,?,?)",
                  (cid, de, vers, detail, time.time()))
        return True


def maj_champs(cid, **champs) -> None:
    sets = ", ".join(f"{k}=?" for k in champs) + ", maj_le=?"
    with _verrou, _co() as c:
        c.execute(f"UPDATE courriers SET {sets} WHERE id=?", [*champs.values(), time.time(), cid])


def maj_postal(cid, cible) -> bool:
    with _verrou, _co() as c:
        r = c.execute("SELECT statut_postal FROM courriers WHERE id=?", (cid,)).fetchone()
        if r is None or not domaine.transition_postale_permise(r["statut_postal"], cible):
            return False
        c.execute("UPDATE courriers SET statut_postal=?, maj_le=? WHERE id=?",
                  (cible, time.time(), cid))
        c.execute("INSERT INTO journal(courrier_id,de,vers,detail,le) VALUES(?,?,?,?,?)",
                  (cid, r["statut_postal"], cible, "postal", time.time()))
        return True


def evenement_deja_vu(event_id) -> bool:
    """Marque l'événement ; True s'il avait déjà été traité (déduplication webhook)."""
    with _verrou, _co() as c:
        try:
            c.execute("INSERT INTO evenements(id,le) VALUES(?,?)", (event_id, time.time()))
            return False
        except sqlite3.IntegrityError:
            return True
