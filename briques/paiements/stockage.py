"""Persistance de la brique paiements (SQLite). Tout est cloisonné par `solution` (le tenant) :
une solution ne voit JAMAIS les comptes connectés ni les paiements d'une autre (fail-closed,
404 plutôt que 403 → on ne révèle pas l'existence). Le `solution` est dérivé de la clé API
(sha256 tronqué) côté `main.py` : la clé reste le secret, jamais stockée en clair.

Pur SQL + stdlib (sqlite3, uuid). Aucune logique métier ici : les calculs/transitions vivent
dans `domaine.py`, les appels prestataires dans `fournisseurs.py`."""
from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timezone

_DB = os.getenv("PAIEMENTS_DB", "/data/paiements.db")


def _maintenant() -> str:
    return datetime.now(timezone.utc).isoformat()


def _id() -> str:
    return uuid.uuid4().hex


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_DB)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init() -> None:
    """Crée le schéma si besoin (idempotent)."""
    os.makedirs(os.path.dirname(_DB) or ".", exist_ok=True)
    with _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS comptes_connectes (
                id TEXT PRIMARY KEY, solution TEXT NOT NULL, ref_externe TEXT,
                nom TEXT, email TEXT, pays TEXT DEFAULT 'FR',
                statut TEXT NOT NULL DEFAULT 'cree', cree_le TEXT);
            CREATE INDEX IF NOT EXISTS idx_cc_solution ON comptes_connectes(solution);
            CREATE INDEX IF NOT EXISTS idx_cc_ref ON comptes_connectes(ref_externe);

            CREATE TABLE IF NOT EXISTS paiements (
                id TEXT PRIMARY KEY, solution TEXT NOT NULL, compte_id TEXT NOT NULL,
                ref_externe TEXT, montant_cents INTEGER NOT NULL, commission_cents INTEGER NOT NULL,
                net_cents INTEGER NOT NULL, devise TEXT NOT NULL DEFAULT 'EUR',
                statut TEXT NOT NULL DEFAULT 'cree', description TEXT DEFAULT '',
                cree_le TEXT, maj_le TEXT);
            CREATE INDEX IF NOT EXISTS idx_paie_solution ON paiements(solution);
            CREATE INDEX IF NOT EXISTS idx_paie_ref ON paiements(ref_externe);

            -- Empreintes de carte (S279b) : carte enregistrée sans débit, débitable hors-session.
            CREATE TABLE IF NOT EXISTS empreintes (
                id TEXT PRIMARY KEY, solution TEXT NOT NULL, compte_id TEXT NOT NULL,
                customer_ref TEXT, setup_ref TEXT, pm_ref TEXT,
                statut TEXT NOT NULL DEFAULT 'cree', marque TEXT, last4 TEXT,
                description TEXT DEFAULT '', cree_le TEXT, maj_le TEXT);
            CREATE INDEX IF NOT EXISTS idx_emp_solution ON empreintes(solution);

            CREATE TABLE IF NOT EXISTS cagnottes (
                id TEXT PRIMARY KEY, solution TEXT NOT NULL,
                cible_cents INTEGER NOT NULL, devise TEXT NOT NULL DEFAULT 'EUR',
                description TEXT DEFAULT '', compte_id TEXT,
                commission_bps INTEGER NOT NULL DEFAULT 0,
                statut TEXT NOT NULL DEFAULT 'ouverte', cree_le TEXT);
            CREATE INDEX IF NOT EXISTS idx_cag_solution ON cagnottes(solution);

            CREATE TABLE IF NOT EXISTS contributions (
                id TEXT PRIMARY KEY, cagnotte_id TEXT NOT NULL,
                sorte TEXT NOT NULL, montant_cents INTEGER NOT NULL,
                nom TEXT DEFAULT '', source TEXT DEFAULT '', note TEXT DEFAULT '',
                paiement_id TEXT, cree_le TEXT);
            CREATE INDEX IF NOT EXISTS idx_contrib_cagnotte ON contributions(cagnotte_id);
            """
        )
        try:   # S277 : remboursement partiel (montant déjà rendu)
            c.execute("ALTER TABLE paiements ADD COLUMN rembourse_cents INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass


# Schéma prêt dès l'import (idempotent) : robuste même sans événement de démarrage (TestClient).
init()


def _compte_dict(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "ref_externe": r["ref_externe"], "nom": r["nom"], "email": r["email"],
            "pays": r["pays"], "statut": r["statut"], "cree_le": r["cree_le"]}


def _paiement_dict(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "compte_id": r["compte_id"], "ref_externe": r["ref_externe"],
            "montant_cents": r["montant_cents"], "commission_cents": r["commission_cents"],
            "net_cents": r["net_cents"], "devise": r["devise"], "statut": r["statut"],
            "description": r["description"] or "", "cree_le": r["cree_le"], "maj_le": r["maj_le"],
            "rembourse_cents": r["rembourse_cents"]}


# ── Comptes connectés (vendeurs) ─────────────────────────────────
def creer_compte(solution: str, ref_externe: str, statut: str, *, nom: str = "",
                 email: str = "", pays: str = "FR") -> dict:
    cid = _id()
    with _conn() as c:
        c.execute("INSERT INTO comptes_connectes (id, solution, ref_externe, nom, email, pays, "
                  "statut, cree_le) VALUES (?,?,?,?,?,?,?,?)",
                  (cid, solution, ref_externe, nom, email, pays, statut, _maintenant()))
        r = c.execute("SELECT * FROM comptes_connectes WHERE id=?", (cid,)).fetchone()
    return _compte_dict(r)


def lire_compte(solution: str, compte_id: str) -> dict | None:
    """Cloisonné : un compte d'une AUTRE solution renvoie None (invisible)."""
    with _conn() as c:
        r = c.execute("SELECT * FROM comptes_connectes WHERE id=? AND solution=?",
                      (compte_id, solution)).fetchone()
    return _compte_dict(r) if r else None


def lister_comptes(solution: str) -> list:
    with _conn() as c:
        rows = c.execute("SELECT * FROM comptes_connectes WHERE solution=? ORDER BY cree_le DESC",
                         (solution,)).fetchall()
    return [_compte_dict(r) for r in rows]


def maj_statut_compte(compte_id: str, statut: str) -> None:
    with _conn() as c:
        c.execute("UPDATE comptes_connectes SET statut=? WHERE id=?", (statut, compte_id))


def compte_par_ref(ref_externe: str) -> dict | None:
    """Retrouve un compte par sa référence prestataire (pour les webhooks, non scopé)."""
    with _conn() as c:
        r = c.execute("SELECT * FROM comptes_connectes WHERE ref_externe=?", (ref_externe,)).fetchone()
    return (_compte_dict(r) | {"solution": r["solution"], "id": r["id"]}) if r else None


# ── Paiements ────────────────────────────────────────────────────
def creer_paiement(solution: str, compte_id: str, ref_externe: str, montant_cents: int,
                   commission_cents: int, net_cents: int, devise: str, statut: str,
                   description: str = "") -> dict:
    pid = _id()
    now = _maintenant()
    with _conn() as c:
        c.execute("INSERT INTO paiements (id, solution, compte_id, ref_externe, montant_cents, "
                  "commission_cents, net_cents, devise, statut, description, cree_le, maj_le) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, solution, compte_id, ref_externe, montant_cents, commission_cents,
                   net_cents, devise, statut, description, now, now))
        r = c.execute("SELECT * FROM paiements WHERE id=?", (pid,)).fetchone()
    return _paiement_dict(r)


def lire_paiement(solution: str, paiement_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM paiements WHERE id=? AND solution=?",
                      (paiement_id, solution)).fetchone()
    return _paiement_dict(r) if r else None


def lister_paiements(solution: str) -> list:
    with _conn() as c:
        rows = c.execute("SELECT * FROM paiements WHERE solution=? ORDER BY cree_le DESC",
                         (solution,)).fetchall()
    return [_paiement_dict(r) for r in rows]


def maj_statut_paiement(paiement_id: str, statut: str, ref_externe: str | None = None) -> None:
    with _conn() as c:
        if ref_externe is not None:
            c.execute("UPDATE paiements SET statut=?, ref_externe=?, maj_le=? WHERE id=?",
                      (statut, ref_externe, _maintenant(), paiement_id))
        else:
            c.execute("UPDATE paiements SET statut=?, maj_le=? WHERE id=?",
                      (statut, _maintenant(), paiement_id))


def ajouter_remboursement(paiement_id: str, montant_cents: int, total: bool) -> None:
    """Cumule un remboursement ; un remboursement du solde bascule le paiement en `rembourse`."""
    with _conn() as c:
        if total:
            c.execute("UPDATE paiements SET rembourse_cents=montant_cents, statut='rembourse', "
                      "maj_le=? WHERE id=?", (_maintenant(), paiement_id))
        else:
            c.execute("UPDATE paiements SET rembourse_cents=rembourse_cents+?, maj_le=? WHERE id=?",
                      (montant_cents, _maintenant(), paiement_id))


def paiement_par_ref(ref_externe: str) -> dict | None:
    """Retrouve un paiement par sa référence prestataire (pour les webhooks, non scopé)."""
    with _conn() as c:
        r = c.execute("SELECT * FROM paiements WHERE ref_externe=?", (ref_externe,)).fetchone()
    return (_paiement_dict(r) | {"solution": r["solution"]}) if r else None


# ── Empreintes de carte (S279b) ──────────────────────────────────
def creer_empreinte(solution: str, compte_id: str, res: dict, description: str = "") -> dict:
    eid, now = _id(), _maintenant()
    with _conn() as c:
        c.execute("INSERT INTO empreintes (id, solution, compte_id, customer_ref, setup_ref, pm_ref, "
                  "statut, marque, last4, description, cree_le, maj_le) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (eid, solution, compte_id, res.get("customer_ref"), res.get("setup_ref"),
                   res.get("pm_ref"), res.get("statut", "cree"), res.get("marque"), res.get("last4"),
                   description, now, now))
    return lire_empreinte(solution, eid)


def lire_empreinte(solution: str, empreinte_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM empreintes WHERE id=? AND solution=?",
                      (empreinte_id, solution)).fetchone()
    return dict(r) if r else None


def maj_empreinte(empreinte_id: str, statut: str, pm_ref=None, marque=None, last4=None) -> None:
    with _conn() as c:
        c.execute("UPDATE empreintes SET statut=?, pm_ref=COALESCE(?,pm_ref), marque=COALESCE(?,marque), "
                  "last4=COALESCE(?,last4), maj_le=? WHERE id=?",
                  (statut, pm_ref, marque, last4, _maintenant(), empreinte_id))


def verrouiller_debit_empreinte(empreinte_id: str) -> bool:
    """Réserve ATOMIQUEMENT le droit de débiter (une seule fois) : enregistree → debit_en_cours."""
    with _conn() as c:
        return c.execute("UPDATE empreintes SET statut='debit_en_cours', maj_le=? WHERE id=? "
                         "AND statut='enregistree'", (_maintenant(), empreinte_id)).rowcount == 1


# ── Cagnottes (S166) ─────────────────────────────────────────────
# Le SOLDE n'est jamais stocké : il est recalculé par jointure à chaque lecture
# (contributions externes + contributions digitales dont le paiement est PAYÉ).
# Rien à désynchroniser quand un webhook Stripe fait passer un paiement à « payé ».
_SQL_SOLDE = """
    SELECT COALESCE(SUM(co.montant_cents), 0) FROM contributions co
    LEFT JOIN paiements p ON p.id = co.paiement_id
    WHERE co.cagnotte_id = ?
      AND (co.sorte = 'externe' OR p.statut = 'paye')
"""


def _cagnotte_dict(c: sqlite3.Connection, r: sqlite3.Row) -> dict:
    solde = c.execute(_SQL_SOLDE, (r["id"],)).fetchone()[0]
    return {"id": r["id"], "cible_cents": r["cible_cents"], "devise": r["devise"],
            "description": r["description"] or "", "compte_id": r["compte_id"],
            "commission_bps": r["commission_bps"], "statut": r["statut"],
            "solde_cents": int(solde), "cree_le": r["cree_le"]}


def creer_cagnotte(solution: str, cible_cents: int, devise: str, description: str,
                   compte_id: str | None, commission_bps: int, statut: str) -> dict:
    cid = _id()
    with _conn() as c:
        c.execute("INSERT INTO cagnottes (id, solution, cible_cents, devise, description, "
                  "compte_id, commission_bps, statut, cree_le) VALUES (?,?,?,?,?,?,?,?,?)",
                  (cid, solution, cible_cents, devise, description, compte_id,
                   commission_bps, statut, _maintenant()))
        r = c.execute("SELECT * FROM cagnottes WHERE id=?", (cid,)).fetchone()
        return _cagnotte_dict(c, r)


def lire_cagnotte(solution: str, cagnotte_id: str) -> dict | None:
    """Cloisonné : la cagnotte d'une AUTRE solution renvoie None (invisible)."""
    with _conn() as c:
        r = c.execute("SELECT * FROM cagnottes WHERE id=? AND solution=?",
                      (cagnotte_id, solution)).fetchone()
        return _cagnotte_dict(c, r) if r else None


def cagnotte_par_id(cagnotte_id: str) -> dict | None:
    """Lecture par capability (la connaissance de l'id) : sert la vue PUBLIQUE des payeurs
    et la contribution digitale — la `solution` est renvoyée pour l'usage interne, à ne
    JAMAIS exposer telle quelle."""
    with _conn() as c:
        r = c.execute("SELECT * FROM cagnottes WHERE id=?", (cagnotte_id,)).fetchone()
        return (_cagnotte_dict(c, r) | {"solution": r["solution"]}) if r else None


def lister_cagnottes(solution: str) -> list:
    with _conn() as c:
        rows = c.execute("SELECT * FROM cagnottes WHERE solution=? ORDER BY cree_le DESC",
                         (solution,)).fetchall()
        return [_cagnotte_dict(c, r) for r in rows]


def maj_statut_cagnotte(cagnotte_id: str, statut: str) -> None:
    with _conn() as c:
        c.execute("UPDATE cagnottes SET statut=? WHERE id=?", (statut, cagnotte_id))


def ajouter_contribution(cagnotte_id: str, sorte: str, montant_cents: int, *, nom: str = "",
                         source: str = "", note: str = "", paiement_id: str | None = None) -> dict:
    coid = _id()
    with _conn() as c:
        c.execute("INSERT INTO contributions (id, cagnotte_id, sorte, montant_cents, nom, "
                  "source, note, paiement_id, cree_le) VALUES (?,?,?,?,?,?,?,?,?)",
                  (coid, cagnotte_id, sorte, montant_cents, nom, source, note,
                   paiement_id, _maintenant()))
    return {"id": coid, "cagnotte_id": cagnotte_id, "sorte": sorte,
            "montant_cents": montant_cents, "nom": nom, "source": source, "note": note,
            "paiement_id": paiement_id}


def lister_contributions(cagnotte_id: str) -> list:
    with _conn() as c:
        rows = c.execute(
            "SELECT co.*, p.statut AS statut_paiement FROM contributions co "
            "LEFT JOIN paiements p ON p.id = co.paiement_id "
            "WHERE co.cagnotte_id=? ORDER BY co.cree_le", (cagnotte_id,)).fetchall()
    return [{"id": r["id"], "sorte": r["sorte"], "montant_cents": r["montant_cents"],
             "nom": r["nom"] or "", "source": r["source"] or "", "note": r["note"] or "",
             "paiement_id": r["paiement_id"], "statut_paiement": r["statut_paiement"],
             "cree_le": r["cree_le"]} for r in rows]
