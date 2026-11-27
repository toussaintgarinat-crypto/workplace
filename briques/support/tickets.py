"""File de support : tickets dédoublonnés par empreinte d'erreur (S249a).

SQLite (stdlib) : l'unicité (app, empreinte) garantit le dédoublonnage même sous écritures
concurrentes. L'historique est append-only (triggers) : on ne réécrit jamais ce qui a été fait.
Les titres/culprits stockés sont DÉJÀ masqués par l'appelant (`masque.masquer`).
"""
import hashlib
import re
import sqlite3
import threading
from datetime import datetime, timezone

_TITRE_MAX = 300
_RE_HEXA = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_RE_NOMBRE = re.compile(r"\d+")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  app TEXT NOT NULL, version TEXT, empreinte TEXT NOT NULL,
  titre TEXT NOT NULL, culprit TEXT NOT NULL DEFAULT '', niveau TEXT NOT NULL DEFAULT 'error',
  statut TEXT NOT NULL DEFAULT 'ouvert',
  occurrences INTEGER NOT NULL DEFAULT 0, utilisateurs INTEGER NOT NULL DEFAULT 0,
  premier_vu TEXT NOT NULL, dernier_vu TEXT NOT NULL,
  source TEXT NOT NULL, source_id TEXT NOT NULL,
  UNIQUE (app, empreinte)
);
CREATE TABLE IF NOT EXISTS historique (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_id INTEGER NOT NULL, ts TEXT NOT NULL, acteur TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS historique_no_update BEFORE UPDATE ON historique
  BEGIN SELECT RAISE(ABORT, 'historique append-only'); END;
CREATE TRIGGER IF NOT EXISTS historique_no_delete BEFORE DELETE ON historique
  BEGIN SELECT RAISE(ABORT, 'historique append-only'); END;
"""


def empreinte_erreur(app: str, titre: str, culprit: str = "") -> str:
    """Empreinte stable : les nombres et identifiants hexa du titre sont neutralisés pour que
    « Timeout après 31s » et « … 45s » forment UN incident."""
    t = _RE_HEXA.sub("H", titre)
    t = _RE_NOMBRE.sub("N", t)
    return hashlib.sha256(f"{app}|{t}|{culprit}".encode()).hexdigest()[:16]


def _maintenant() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Tickets:
    def __init__(self, chemin: str):
        self._chemin = chemin
        self._verrou = threading.Lock()
        with self._con() as con:
            con.executescript(_SCHEMA)

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._chemin)
        con.row_factory = sqlite3.Row
        return con

    def enregistrer(self, app, source, source_id, titre, culprit, niveau, occurrences,
                    utilisateurs, premier_vu, dernier_vu, version=None):
        titre, culprit = str(titre)[:_TITRE_MAX], str(culprit)[:_TITRE_MAX]
        emp = empreinte_erreur(app, titre, culprit)
        with self._verrou, self._con() as con:
            ligne = con.execute("SELECT * FROM tickets WHERE app=? AND empreinte=?", (app, emp)).fetchone()
            if ligne is None:
                cur = con.execute(
                    "INSERT INTO tickets (app, version, empreinte, titre, culprit, niveau, occurrences,"
                    " utilisateurs, premier_vu, dernier_vu, source, source_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (app, version, emp, titre, culprit, niveau, occurrences, utilisateurs,
                     premier_vu, dernier_vu, source, str(source_id)))
                tid, cree = cur.lastrowid, True
                self._journaliser(con, tid, source, "cree", f"{occurrences} occurrence(s)")
            else:
                tid, cree = ligne["id"], False
                con.execute(
                    "UPDATE tickets SET occurrences=MAX(occurrences,?), utilisateurs=MAX(utilisateurs,?),"
                    " premier_vu=MIN(premier_vu,?), dernier_vu=MAX(dernier_vu,?), version=COALESCE(?,version)"
                    " WHERE id=?", (occurrences, utilisateurs, premier_vu, dernier_vu, version, tid))
                self._journaliser(con, tid, source, "mis_a_jour", f"{occurrences} occurrence(s)")
            return dict(con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()), cree

    @staticmethod
    def _journaliser(con, ticket_id, acteur, action, detail=""):
        con.execute("INSERT INTO historique (ticket_id, ts, acteur, action, detail) VALUES (?,?,?,?,?)",
                    (ticket_id, _maintenant(), acteur, action, detail[:500]))

    def journaliser(self, ticket_id, acteur, action, detail=""):
        with self._verrou, self._con() as con:
            self._journaliser(con, ticket_id, acteur, action, detail)

    def lister(self, statut=None, app=None, limite=50):
        sql, args = "SELECT * FROM tickets WHERE 1=1", []
        if statut:
            sql += " AND statut=?"; args.append(statut)
        if app:
            sql += " AND app=?"; args.append(app)
        sql += " ORDER BY dernier_vu DESC, id DESC LIMIT ?"; args.append(max(1, min(int(limite), 200)))
        with self._con() as con:
            return [dict(r) for r in con.execute(sql, args)]

    def lire(self, ticket_id: int):
        with self._con() as con:
            r = con.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            return dict(r) if r else None

    def historique(self, ticket_id: int):
        with self._con() as con:
            return [dict(r) for r in con.execute(
                "SELECT ts, acteur, action, detail FROM historique WHERE ticket_id=? ORDER BY id",
                (ticket_id,))]
