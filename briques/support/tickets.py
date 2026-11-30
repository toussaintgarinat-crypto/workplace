"""File de support : tickets dédoublonnés par empreinte d'erreur (S249a).

SQLite (stdlib) : l'unicité (app, empreinte) garantit le dédoublonnage. `enregistrer` ouvre une
transaction d'écriture (BEGIN IMMEDIATE) AVANT de lire : deux processus/instances sur la même base
sont sérialisés, sans IntegrityError (repli défensif sur la branche « mise à jour » sinon).
L'historique est append-only (triggers). Les titres/culprits stockés sont DÉJÀ masqués par
l'appelant (`masque.masquer`).
"""
import contextlib
import hashlib
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

_TITRE_MAX = 300
_RE_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
# hexa d'au moins 8 caractères contenant au moins un chiffre (un mot comme « defacedbeef » reste intact)
_RE_HEXA = re.compile(r"\b(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,}\b")
_RE_NOMBRE = re.compile(r"\d+")
_RE_APP = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")
_RE_SOURCE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_PLAFOND_COMPTE = 10**9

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
CREATE TABLE IF NOT EXISTS contributions (
  ticket_id INTEGER NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
  occurrences INTEGER NOT NULL, utilisateurs INTEGER NOT NULL,
  PRIMARY KEY (ticket_id, source, source_id)
);
CREATE TABLE IF NOT EXISTS historique (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_id INTEGER NOT NULL, ts TEXT NOT NULL, acteur TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS signalements (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_id INTEGER NOT NULL, ts TEXT NOT NULL, utilisateur TEXT NOT NULL DEFAULT '',
  version TEXT NOT NULL DEFAULT '', chemin TEXT NOT NULL DEFAULT '',
  commentaire TEXT NOT NULL DEFAULT '', erreur_recente TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS triages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL, ts TEXT NOT NULL,
  nature TEXT NOT NULL, hypothese TEXT NOT NULL DEFAULT '', action_proposee TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reponses (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL, ts TEXT NOT NULL, texte TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS historique_no_update BEFORE UPDATE ON historique
  BEGIN SELECT RAISE(ABORT, 'historique append-only'); END;
CREATE TRIGGER IF NOT EXISTS historique_no_delete BEFORE DELETE ON historique
  BEGIN SELECT RAISE(ABORT, 'historique append-only'); END;
"""


def empreinte_erreur(app: str, titre: str, culprit: str = "") -> str:
    """Empreinte stable : UUID, identifiants hexa et nombres du titre sont neutralisés pour que
    « Timeout après 31s » et « … 45s » forment UN incident. Compromis assumé : TOUS les nombres
    sont écrasés (404 et 503 fusionnent si même culprit)."""
    t = _RE_UUID.sub("H", titre)
    t = _RE_HEXA.sub("H", t)
    t = _RE_NOMBRE.sub("N", t)
    return hashlib.sha256(f"{app}|{t}|{culprit}".encode()).hexdigest()[:16]


def _maintenant() -> str:
    return _formater(datetime.now(timezone.utc))


def _formater(d: datetime) -> str:
    """UTC `YYYY-MM-DDTHH:MM:SSZ`, année sur 4 chiffres quelle que soit la plateforme."""
    return f"{d.year:04d}-{d.month:02d}-{d.day:02d}T{d.hour:02d}:{d.minute:02d}:{d.second:02d}Z"


def _compte(v) -> int:
    """Compteur entier, borné [0, _PLAFOND_COMPTE] ; tout ce qui n'est pas un nombre devient 0."""
    try:
        n = int(v)
    except (ValueError, TypeError, OverflowError):
        return 0
    return min(max(0, n), _PLAFOND_COMPTE)


def _valeur_courte(v, motif: re.Pattern, libelle: str) -> str:
    """Identifiant court (app, source) : refusé sans écho de la valeur si hors motif."""
    if not isinstance(v, str) or not motif.fullmatch(v):
        raise ValueError(f"{libelle} invalide")
    return v


def _horodatage(v) -> str:
    """ISO 8601 -> UTC `YYYY-MM-DDTHH:MM:SSZ` (secondes tronquées). Toute valeur absente, vide,
    non-chaîne, illisible ou hors plage devient l'heure courante : jamais de texte libre stocké ni de
    valeur qui fausse MIN/MAX."""
    if not isinstance(v, str):
        return _maintenant()
    try:
        d = datetime.fromisoformat(v.strip())
        d = d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)
        return _formater(d)
    except (ValueError, OverflowError):
        return _maintenant()


class Tickets:
    def __init__(self, chemin: str):
        self._chemin = chemin
        self._verrou = threading.Lock()
        dossier = os.path.dirname(chemin)
        if dossier:
            os.makedirs(dossier, exist_ok=True)
        with self._lecture() as con:
            con.executescript(_SCHEMA)
            # Migration : tickets d'une ancienne base sans contribution -> une contribution initiale
            con.execute(
                "INSERT OR IGNORE INTO contributions (ticket_id, source, source_id, occurrences, utilisateurs)"
                " SELECT id, source, source_id, occurrences, utilisateurs FROM tickets"
                " WHERE id NOT IN (SELECT ticket_id FROM contributions)")

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._chemin, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        return con

    @contextlib.contextmanager
    def _lecture(self):
        with contextlib.closing(self._con()) as con:
            yield con

    @contextlib.contextmanager
    def _tx(self):
        """Transaction d'écriture immédiate (verrou SQLite pris avant toute lecture), puis fermeture."""
        with contextlib.closing(self._con()) as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")

    def enregistrer(self, app, source, source_id, titre, culprit, niveau, occurrences,
                    utilisateurs, premier_vu, dernier_vu, version=None):
        app = _valeur_courte(app, _RE_APP, "app")
        source = _valeur_courte(source, _RE_SOURCE, "source")
        titre = "" if titre is None else str(titre)[:_TITRE_MAX]
        culprit = "" if culprit is None else str(culprit)[:_TITRE_MAX]
        occurrences, utilisateurs = _compte(occurrences), _compte(utilisateurs)
        emp = empreinte_erreur(app, titre, culprit)
        premier_vu, dernier_vu = _horodatage(premier_vu), _horodatage(dernier_vu)
        source_id = str(source_id)
        with self._verrou, self._tx() as con:
            return self._enregistrer(con, app, source, source_id, titre, culprit, niveau, occurrences,
                                     utilisateurs, premier_vu, dernier_vu, version, emp)

    def _enregistrer(self, con, app, source, source_id, titre, culprit, niveau, occurrences,
                     utilisateurs, premier_vu, dernier_vu, version, emp):
        if True:
            ligne = con.execute("SELECT * FROM tickets WHERE app=? AND empreinte=?", (app, emp)).fetchone()
            if ligne is None:
                cur = con.execute(
                    "INSERT INTO tickets (app, version, empreinte, titre, culprit, niveau, occurrences,"
                    " utilisateurs, premier_vu, dernier_vu, source, source_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (app, version, emp, titre, culprit, niveau, occurrences, utilisateurs,
                     premier_vu, dernier_vu, source, source_id))
                tid, cree = cur.lastrowid, True
                self._journaliser(con, tid, source, "cree", f"{occurrences} occurrence(s)")
            else:
                tid, cree = ligne["id"], False
                con.execute(
                    "UPDATE tickets SET premier_vu=MIN(premier_vu,?), dernier_vu=MAX(dernier_vu,?),"
                    " version=COALESCE(?,version) WHERE id=?", (premier_vu, dernier_vu, version, tid))
                self._journaliser(con, tid, source, "mis_a_jour", f"{occurrences} occurrence(s)")
            # Une issue source = une contribution (jamais de baisse par issue) ; le ticket somme les
            # issues. Les utilisateurs ne se dédupliquent pas entre issues : on garde le MAX.
            con.execute(
                "INSERT INTO contributions (ticket_id, source, source_id, occurrences, utilisateurs)"
                " VALUES (?,?,?,?,?) ON CONFLICT (ticket_id, source, source_id) DO UPDATE SET"
                " occurrences=MAX(occurrences, excluded.occurrences),"
                " utilisateurs=MAX(utilisateurs, excluded.utilisateurs)",
                (tid, source, source_id, occurrences, utilisateurs))
            con.execute(
                "UPDATE tickets SET occurrences=(SELECT SUM(occurrences) FROM contributions WHERE ticket_id=?),"
                " utilisateurs=(SELECT MAX(utilisateurs) FROM contributions WHERE ticket_id=?) WHERE id=?",
                (tid, tid, tid))
            return dict(con.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()), cree

    @staticmethod
    def _journaliser(con, ticket_id, acteur, action, detail=""):
        con.execute("INSERT INTO historique (ticket_id, ts, acteur, action, detail) VALUES (?,?,?,?,?)",
                    (ticket_id, _maintenant(), acteur, action, detail[:500]))

    def journaliser(self, ticket_id, acteur, action, detail=""):
        with self._verrou, self._tx() as con:
            self._journaliser(con, ticket_id, acteur, action, detail)

    def lister(self, statut=None, app=None, limite=50):
        sql, args = "SELECT * FROM tickets WHERE 1=1", []
        if statut:
            sql += " AND statut=?"; args.append(statut)
        if app:
            sql += " AND app=?"; args.append(app)
        sql += " ORDER BY dernier_vu DESC, id DESC LIMIT ?"; args.append(max(1, min(int(limite), 200)))
        with self._lecture() as con:
            return [dict(r) for r in con.execute(sql, args)]

    def lire(self, ticket_id: int):
        with self._lecture() as con:
            r = con.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            return dict(r) if r else None

    def historique(self, ticket_id: int):
        with self._lecture() as con:
            return [dict(r) for r in con.execute(
                "SELECT ts, acteur, action, detail FROM historique WHERE ticket_id=? ORDER BY id",
                (ticket_id,))]

    def signaler(self, app, champs: dict):
        """Enregistre un signalement public (champs DÉJÀ masqués) en UNE transaction : un ticket
        dédoublonné par empreinte (erreur récente ou chemin), une occurrence par signalement,
        utilisateurs distincts. Un signalement sur un ticket clos le ROUVRE (régression visible)."""
        app = _valeur_courte(app, _RE_APP, "app")
        chemin = champs["chemin"]
        titre = (champs["erreur_recente"] or f"Signalement utilisateur sur {chemin or '/'}")[:_TITRE_MAX]
        culprit = chemin[:_TITRE_MAX]
        sid = secrets.token_hex(8)
        emp = empreinte_erreur(app, titre, culprit)
        premier = dernier = _maintenant()
        with self._verrou, self._tx() as con:
            t, cree = self._enregistrer(con, app, "signalement", sid, titre, culprit, "info", 1, 0,
                                        premier, dernier, champs["version"] or None, emp)
            con.execute(
                "INSERT INTO signalements (ticket_id, ts, utilisateur, version, chemin, commentaire,"
                " erreur_recente) VALUES (?,?,?,?,?,?,?)",
                (t["id"], _maintenant(), champs["utilisateur"], champs["version"], chemin,
                 champs["commentaire"], champs["erreur_recente"]))
            n = con.execute("SELECT COUNT(DISTINCT utilisateur) FROM signalements"
                            " WHERE ticket_id=? AND utilisateur<>''", (t["id"],)).fetchone()[0]
            con.execute(
                "INSERT INTO contributions (ticket_id, source, source_id, occurrences, utilisateurs)"
                " VALUES (?,?,?,0,?) ON CONFLICT (ticket_id, source, source_id)"
                " DO UPDATE SET utilisateurs=excluded.utilisateurs", (t["id"], "signalement", "_utilisateurs", n))
            con.execute("UPDATE tickets SET utilisateurs=(SELECT MAX(utilisateurs) FROM contributions"
                        " WHERE ticket_id=?) WHERE id=?", (t["id"], t["id"]))
            if t["statut"] == "clos":
                con.execute("UPDATE tickets SET statut='ouvert' WHERE id=?", (t["id"],))
                self._journaliser(con, t["id"], "signalement", "rouvert", "nouveau signalement")
        return t["id"], cree

    def signalements(self, ticket_id: int, limite: int = 5):
        with self._lecture() as con:
            return [dict(r) for r in con.execute(
                "SELECT ts, utilisateur, version, chemin, commentaire, erreur_recente FROM signalements"
                " WHERE ticket_id=? ORDER BY id DESC LIMIT ?", (ticket_id, limite))]

    # --- S249c : triage, réponse, clôture ---------------------------------------------------------
    def triager(self, ticket_id, nature, hypothese, action_proposee, acteur="assistant"):
        """Note de triage (texte DÉJÀ masqué par l'appelant). None si le ticket n'existe pas."""
        with self._verrou, self._tx() as con:
            if con.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone() is None:
                return None
            con.execute("INSERT INTO triages (ticket_id, ts, nature, hypothese, action_proposee)"
                        " VALUES (?,?,?,?,?)", (ticket_id, _maintenant(), nature, hypothese, action_proposee))
            self._journaliser(con, ticket_id, acteur, "triage", nature)
        return True

    def dernier_triage(self, ticket_id):
        with self._lecture() as con:
            r = con.execute("SELECT ts, nature, hypothese, action_proposee FROM triages"
                            " WHERE ticket_id=? ORDER BY id DESC LIMIT 1", (ticket_id,)).fetchone()
            return dict(r) if r else None

    def repondre(self, ticket_id, texte, acteur="assistant"):
        """Réponse destinée aux auteurs des signalements. None : ticket inconnu ; False : aucun
        signalement (pas de destinataire : une erreur GlitchTip n'a personne à qui répondre)."""
        with self._verrou, self._tx() as con:
            if con.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone() is None:
                return None
            if con.execute("SELECT 1 FROM signalements WHERE ticket_id=? LIMIT 1", (ticket_id,)).fetchone() is None:
                return False
            con.execute("INSERT INTO reponses (ticket_id, ts, texte) VALUES (?,?,?)",
                        (ticket_id, _maintenant(), texte))
            self._journaliser(con, ticket_id, acteur, "reponse", texte[:200])
        return True

    def reponses_pour(self, app, utilisateur, limite=5):
        """Réponses aux tickets où CET utilisateur (identifiant opaque) a signalé, pour cette app."""
        if not utilisateur:
            return []
        with self._lecture() as con:
            return [dict(r) for r in con.execute(
                "SELECT r.ts, r.texte FROM reponses r JOIN tickets t ON t.id=r.ticket_id"
                " WHERE t.app=? AND r.ticket_id IN (SELECT ticket_id FROM signalements WHERE utilisateur=?)"
                " ORDER BY r.id DESC LIMIT ?", (app, utilisateur, limite))]

    def changer_statut(self, ticket_id, statut, acteur="assistant"):
        """Clôture / réouverture, journalisées. None : ticket inconnu ; sinon le ticket."""
        with self._verrou, self._tx() as con:
            if con.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone() is None:
                return None
            con.execute("UPDATE tickets SET statut=? WHERE id=?", (statut, ticket_id))
            self._journaliser(con, ticket_id, acteur, "clos" if statut == "clos" else "rouvert")
            return dict(con.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone())
