"""Catalogue des jumeaux (SQLite) + fichiers GLB sur disque. Multi-tenant : chaque requête est
filtrée par tenant (empreinte de la clé API) — un tenant ne voit, ne lit, ne supprime que les siens."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Optional

_DONNEES = os.getenv("JUMEAUX_DATA", "/data")
_verrou = threading.Lock()


def _db() -> sqlite3.Connection:
    os.makedirs(os.path.join(_DONNEES, "fichiers"), exist_ok=True)
    c = sqlite3.connect(os.path.join(_DONNEES, "jumeaux.db"), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS jumeaux (
        id TEXT PRIMARY KEY, tenant TEXT NOT NULL, nom TEXT NOT NULL, type TEXT NOT NULL,
        statut TEXT NOT NULL, message TEXT, cree_le TEXT NOT NULL, termine_le TEXT,
        zone TEXT, meta TEXT, fichier TEXT)""")
    return c


def _maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ligne(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "nom": r["nom"], "type": r["type"], "statut": r["statut"],
            "message": r["message"], "cree_le": r["cree_le"], "termine_le": r["termine_le"],
            "zone": json.loads(r["zone"]) if r["zone"] else None,
            "meta": json.loads(r["meta"]) if r["meta"] else None}


def creer(tenant: str, nom: str, type_: str, zone: dict) -> str:
    identifiant = uuid.uuid4().hex[:12]
    with _verrou, _db() as c:
        c.execute("INSERT INTO jumeaux (id, tenant, nom, type, statut, cree_le, zone) VALUES (?,?,?,?,?,?,?)",
                  (identifiant, tenant, nom, type_, "en_cours", _maintenant(), json.dumps(zone)))
    return identifiant


def terminer(identifiant: str, octets: bytes, meta: dict) -> None:
    chemin = os.path.join(_DONNEES, "fichiers", f"{identifiant}.glb")
    partiel = chemin + ".part"
    with open(partiel, "wb") as f:
        f.write(octets)
    os.replace(partiel, chemin)
    with _verrou, _db() as c:
        c.execute("UPDATE jumeaux SET statut='pret', termine_le=?, meta=?, fichier=?, message=NULL WHERE id=?",
                  (_maintenant(), json.dumps(meta), chemin, identifiant))


def echouer(identifiant: str, message: str) -> None:
    with _verrou, _db() as c:
        c.execute("UPDATE jumeaux SET statut='echec', termine_le=?, message=? WHERE id=?",
                  (_maintenant(), message[:500], identifiant))


def lister(tenant: str) -> list[dict]:
    with _db() as c:
        return [_ligne(r) for r in c.execute(
            "SELECT * FROM jumeaux WHERE tenant=? ORDER BY cree_le DESC", (tenant,))]


def lire(tenant: str, identifiant: str) -> Optional[dict]:
    with _db() as c:
        r = c.execute("SELECT * FROM jumeaux WHERE tenant=? AND id=?", (tenant, identifiant)).fetchone()
    return _ligne(r) if r else None


def chemin_glb(tenant: str, identifiant: str) -> Optional[str]:
    with _db() as c:
        r = c.execute("SELECT fichier FROM jumeaux WHERE tenant=? AND id=? AND statut='pret'",
                      (tenant, identifiant)).fetchone()
    return r["fichier"] if r and r["fichier"] and os.path.exists(r["fichier"]) else None


def supprimer(tenant: str, identifiant: str) -> bool:
    with _verrou, _db() as c:
        r = c.execute("SELECT fichier FROM jumeaux WHERE tenant=? AND id=?", (tenant, identifiant)).fetchone()
        if not r:
            return False
        c.execute("DELETE FROM jumeaux WHERE tenant=? AND id=?", (tenant, identifiant))
    if r["fichier"] and os.path.exists(r["fichier"]):
        os.remove(r["fichier"])
    return True


def en_cours(tenant: Optional[str] = None) -> int:
    with _db() as c:
        if tenant:
            return c.execute("SELECT COUNT(*) FROM jumeaux WHERE statut='en_cours' AND tenant=?", (tenant,)).fetchone()[0]
        return c.execute("SELECT COUNT(*) FROM jumeaux WHERE statut='en_cours'").fetchone()[0]


def marquer_interrompus() -> int:
    """Au démarrage : un travail « en_cours » n'a plus de thread (redémarrage) → échec honnête."""
    with _verrou, _db() as c:
        return c.execute("UPDATE jumeaux SET statut='echec', termine_le=?, message=? WHERE statut='en_cours'",
                         (_maintenant(), "Interrompu par un redémarrage de la brique : relance la création.")).rowcount
