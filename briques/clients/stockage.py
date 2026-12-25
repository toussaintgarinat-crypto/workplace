"""SQLite de la brique (CLIENTS_DB). Le jeton d'un lien n'est jamais conservé, seulement son SHA-256."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from domaine import empreinte

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projets(
  id TEXT PRIMARY KEY, venture_id TEXT NOT NULL, titre TEXT NOT NULL, devis TEXT NOT NULL,
  statut TEXT NOT NULL DEFAULT 'propose', preuve TEXT, livraison_finale TEXT, cree_le TEXT NOT NULL,
  devis_id TEXT UNIQUE, mandat TEXT);
CREATE TABLE IF NOT EXISTS etapes(
  projet_id TEXT NOT NULL, rang INTEGER NOT NULL, libelle TEXT NOT NULL, ht_cents INTEGER NOT NULL,
  parts TEXT NOT NULL, tva_cents INTEGER NOT NULL, montant_cents INTEGER NOT NULL,
  condition TEXT NOT NULL, date_due TEXT, etat TEXT NOT NULL DEFAULT 'a_venir',
  livrables TEXT NOT NULL DEFAULT '[]', facture_id TEXT, facture_numero TEXT,
  iban TEXT, session_id TEXT, paiement_ref TEXT, alerte TEXT, prelevement TEXT,
  PRIMARY KEY(projet_id, rang));
CREATE TABLE IF NOT EXISTS liens(
  projet_id TEXT PRIMARY KEY, hache TEXT NOT NULL, expire_le TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evenements(
  id INTEGER PRIMARY KEY AUTOINCREMENT, venture_id TEXT NOT NULL, cle TEXT NOT NULL UNIQUE,
  texte TEXT NOT NULL, envoye INTEGER NOT NULL DEFAULT 0);
"""
_SUIVI = ("etat", "livrables", "facture_id", "facture_numero", "iban", "session_id", "paiement_ref",
          "alerte", "prelevement")
_TOUS = ("a_venir", "livree", "validee", "emission", "facturee", "payee")


def _maintenant() -> datetime:
    return datetime.now(timezone.utc)


@contextmanager
def _db():
    c = sqlite3.connect(os.environ.get("CLIENTS_DB", "/data/clients.db"), timeout=10)
    c.row_factory = sqlite3.Row
    try:
        c.executescript(_SCHEMA)
        with c:
            yield c
    finally:
        c.close()


def _projet(c, ligne) -> dict:
    p = dict(ligne)
    p["devis"] = json.loads(p["devis"])
    p["preuve"] = json.loads(p["preuve"]) if p["preuve"] else None
    p["mandat"] = json.loads(p["mandat"]) if p["mandat"] else None
    p["etapes"] = []
    for e in c.execute("SELECT * FROM etapes WHERE projet_id=? ORDER BY rang", (p["id"],)):
        e = dict(e)
        del e["projet_id"]
        e["parts"], e["livrables"] = json.loads(e["parts"]), json.loads(e["livrables"])
        p["etapes"].append(e)
    return p


def creer_projet(venture_id: str, titre: str, devis: dict, etapes: list[dict]) -> dict:
    pid = uuid.uuid4().hex
    with _db() as c:
        c.execute("INSERT INTO projets(id, venture_id, titre, devis, cree_le, devis_id) VALUES(?,?,?,?,?,?)",
                  (pid, venture_id, titre, json.dumps(devis), _maintenant().isoformat(), devis.get("id")))
        for e in etapes:
            c.execute("INSERT INTO etapes(projet_id, rang, libelle, ht_cents, parts, tva_cents, "
                      "montant_cents, condition, date_due) VALUES(?,?,?,?,?,?,?,?,?)",
                      (pid, e["rang"], e["libelle"], e["ht_cents"], json.dumps(e["parts"]),
                       e["tva_cents"], e["montant_cents"], e["condition"], e["date_due"]))
    return lire_projet(pid, venture_id)


def lire_projet(projet_id: str, venture_id: str | None) -> dict | None:
    with _db() as c:
        l = c.execute("SELECT * FROM projets WHERE id=?", (projet_id,)).fetchone()
        if l is None or (venture_id is not None and l["venture_id"] != venture_id):
            return None
        return _projet(c, l)


def lister(venture_id: str | None) -> list[dict]:
    with _db() as c:
        lignes = c.execute("SELECT * FROM projets WHERE ?1 IS NULL OR venture_id=?1 "
                           "ORDER BY cree_le DESC", (venture_id,)).fetchall()
        return [_projet(c, l) for l in lignes]


def _hacher(jeton: str) -> str:
    return hashlib.sha256(jeton.encode()).hexdigest()


def creer_lien(projet_id: str, jours: int = 30) -> str:
    jeton = secrets.token_urlsafe(32)
    with _db() as c:
        c.execute("INSERT OR REPLACE INTO liens VALUES(?,?,?)",
                  (projet_id, _hacher(jeton), (_maintenant() + timedelta(days=jours)).isoformat()))
    return jeton


def expiration(projet_id: str) -> str | None:
    with _db() as c:
        l = c.execute("SELECT expire_le FROM liens WHERE projet_id=?", (projet_id,)).fetchone()
        return l["expire_le"] if l else None


def revoquer(projet_id: str) -> None:
    with _db() as c:
        c.execute("DELETE FROM liens WHERE projet_id=?", (projet_id,))


def par_jeton(jeton: str) -> dict | None:
    with _db() as c:
        l = c.execute("SELECT p.* FROM liens l JOIN projets p ON p.id=l.projet_id "
                      "WHERE l.hache=? AND l.expire_le>?",
                      (_hacher(jeton), _maintenant().isoformat())).fetchone()
        return _projet(c, l) if l else None


def decider(projet_id: str, decision: str, nom: str, ip: str) -> bool:
    p = lire_projet(projet_id, None)
    if p is None:
        return False
    instantane = {"devis": p["devis"],
                  "etapes": [{k: v for k, v in e.items() if k not in _SUIVI} for e in p["etapes"]]}
    preuve = {"decision": decision, "nom": nom, "ip": ip, "date": _maintenant().isoformat(),
              "instantane": instantane, "empreinte": empreinte(instantane)}
    with _db() as c:
        cur = c.execute("UPDATE projets SET statut=?, preuve=? WHERE id=? AND statut='propose'",
                        (decision, json.dumps(preuve), projet_id))
        return cur.rowcount == 1


def maj_etape(projet_id: str, rang: int, depuis: tuple[str, ...], **champs) -> bool:
    """Écrit seulement si l'étape est encore dans un des états `depuis` (atomique)."""
    assert champs and set(champs) <= set(_SUIVI)
    if "livrables" in champs:
        champs["livrables"] = json.dumps(champs["livrables"])
    sets = ", ".join(f"{k}=?" for k in champs)
    etats = ",".join("?" * len(depuis))
    with _db() as c:
        cur = c.execute(f"UPDATE etapes SET {sets} WHERE projet_id=? AND rang=? AND etat IN ({etats})",
                        (*champs.values(), projet_id, rang, *depuis))
        return cur.rowcount == 1


def noter(projet_id: str, rang: int, **champs) -> None:
    """Écrit quel que soit l'état de l'étape."""
    maj_etape(projet_id, rang, _TOUS, **champs)


def supprimer(projet_id: str) -> bool:
    """Seulement un projet que le client n'a pas accepté."""
    with _db() as c:
        if not c.execute("DELETE FROM projets WHERE id=? AND statut!='accepte'", (projet_id,)).rowcount:
            return False
        c.execute("DELETE FROM etapes WHERE projet_id=?", (projet_id,))
        c.execute("DELETE FROM liens WHERE projet_id=?", (projet_id,))
        return True


def liberer_emissions() -> None:
    """Au démarrage de la gestion (un seul processus) : une émission interrompue redevient rejouable."""
    with _db() as c:
        c.execute("UPDATE etapes SET etat=CASE condition WHEN 'validation' THEN 'validee' "
                  "ELSE 'a_venir' END WHERE etat='emission'")
        c.execute("UPDATE etapes SET prelevement=NULL WHERE prelevement='envoi'")


def definir_mandat(projet_id: str, mandat: dict | None) -> None:
    with _db() as c:
        c.execute("UPDATE projets SET mandat=? WHERE id=?",
                  (json.dumps(mandat) if mandat else None, projet_id))


def reserver_prelevement(projet_id: str, rang: int, ancien: str | None) -> bool:
    """Un seul prélèvement à la fois par étape (atomique)."""
    with _db() as c:
        return c.execute("UPDATE etapes SET prelevement='envoi' WHERE projet_id=? AND rang=? "
                         "AND etat='facturee' AND prelevement IS ?", (projet_id, rang, ancien)).rowcount == 1


def par_paiement(ref: str) -> tuple[str, int] | None:
    with _db() as c:
        l = c.execute("SELECT projet_id, rang FROM etapes WHERE paiement_ref=?", (ref,)).fetchone()
        return (l["projet_id"], l["rang"]) if l else None


def livrer(projet_id: str, url: str) -> None:
    with _db() as c:
        c.execute("UPDATE projets SET livraison_finale=? WHERE id=?", (url, projet_id))


def evenement(p: dict, cle: str, texte: str) -> None:
    """S289 — à signaler au propriétaire. `cle` unique : un rejeu n'ajoute rien."""
    with _db() as c:
        c.execute("INSERT OR IGNORE INTO evenements(venture_id, cle, texte) VALUES (?, ?, ?)",
                  (p["venture_id"], cle, " ".join(f"« {p['titre']} » — {texte}".split())))


def evenements_a_envoyer(venture_id: str | None) -> list[dict]:
    with _db() as c:
        return [dict(x) for x in c.execute(
            "SELECT id, venture_id, texte FROM evenements WHERE envoye=0 "
            "AND (? IS NULL OR venture_id=?) ORDER BY id LIMIT 50", (venture_id, venture_id))]


def evenement_envoye(ident: int, venture_id: str | None) -> None:
    with _db() as c:
        c.execute("UPDATE evenements SET envoye=1 WHERE id=? AND (? IS NULL OR venture_id=?)",
                  (ident, venture_id, venture_id))
