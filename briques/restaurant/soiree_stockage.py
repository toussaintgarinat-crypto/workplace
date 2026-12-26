"""S292 — stockage des soirées à thème (même base que la brique, cloisonné par restaurant)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import soiree_domaine as d
import stockage


def _conn() -> sqlite3.Connection:
    c = stockage._conn()
    stockage._une_fois(c, "soirees", _preparer_schema)
    return c


def _preparer_schema(c: sqlite3.Connection) -> None:
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS soirees (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, titre TEXT NOT NULL, theme TEXT NOT NULL,
            mode TEXT NOT NULL, blindtest INTEGER NOT NULL DEFAULT 0,
            statut TEXT NOT NULL DEFAULT 'brouillon', phase TEXT NOT NULL DEFAULT 'salle',
            question_no INTEGER NOT NULL DEFAULT 0, lancee_le TEXT, terminee_le TEXT, cree_le TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_soiree_en_cours ON soirees(restaurant_id)
            WHERE statut='en_cours';
        CREATE TABLE IF NOT EXISTS soiree_questions (
            soiree_id TEXT NOT NULL REFERENCES soirees(id) ON DELETE CASCADE, numero INTEGER NOT NULL,
            texte TEXT NOT NULL, choix TEXT NOT NULL, bonne INTEGER NOT NULL, reference TEXT,
            PRIMARY KEY (soiree_id, numero));
        CREATE TABLE IF NOT EXISTS soiree_participants (
            id TEXT PRIMARY KEY, soiree_id TEXT NOT NULL REFERENCES soirees(id) ON DELETE CASCADE,
            cle TEXT NOT NULL, nom TEXT NOT NULL, table_id TEXT, table_numero TEXT,
            UNIQUE (soiree_id, cle));
        CREATE TABLE IF NOT EXISTS soiree_reponses (
            participant_id TEXT NOT NULL REFERENCES soiree_participants(id) ON DELETE CASCADE,
            question_no INTEGER NOT NULL, choix INTEGER NOT NULL, correcte INTEGER,
            PRIMARY KEY (participant_id, question_no));
        """
    )


def _il_y_a(**delta) -> str:
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


def _menage(c, rid: str) -> None:
    """Fait à la lecture : clôt les soirées oubliées, efface celles de plus de 12 mois. On LIT
    d'abord : les téléphones passent ici en rafale et ne doivent pas écrire."""
    for r in c.execute("SELECT * FROM soirees WHERE restaurant_id=? AND statut='en_cours' AND lancee_le < ?",
                       (rid, _il_y_a(hours=d.EXPIRATION_H))).fetchall():
        if r["phase"] == "ouverte":
            _noter(c, r["id"], r["question_no"])
        fin = datetime.fromisoformat(r["lancee_le"]) + timedelta(hours=d.EXPIRATION_H)
        c.execute("UPDATE soirees SET statut='terminee', phase='revelee', terminee_le=? WHERE id=?",
                  (fin.isoformat(), r["id"]))
    vieilles = (rid, _il_y_a(days=d.CONSERVATION_J))
    condition = "restaurant_id=? AND COALESCE(terminee_le, cree_le) < ?"
    if c.execute(f"SELECT 1 FROM soirees WHERE {condition}", vieilles).fetchone():
        c.execute(f"DELETE FROM soirees WHERE {condition}", vieilles)


def _soiree(r) -> dict:
    s = dict(r)
    s["blindtest"] = bool(s["blindtest"])
    return s


def _une(c, rid: str, sid: str):
    return c.execute("SELECT * FROM soirees WHERE id=? AND restaurant_id=?", (sid, rid)).fetchone()


def creer(rid: str, titre: str, theme: str, mode: str, blindtest: bool) -> dict:
    sid = stockage._id()
    with _conn() as c:
        c.execute("INSERT INTO soirees (id, restaurant_id, titre, theme, mode, blindtest, cree_le) "
                  "VALUES (?,?,?,?,?,?,?)",
                  (sid, rid, titre, theme, mode, int(blindtest), stockage._maintenant()))
        return _soiree(_une(c, rid, sid))


def lister(rid: str) -> list[dict]:
    with _conn() as c:
        _menage(c, rid)
        return [_soiree(r) for r in c.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM soiree_questions q WHERE q.soiree_id=s.id) AS nb_questions "
            "FROM soirees s WHERE restaurant_id=? ORDER BY cree_le DESC", (rid,))]


def lire(rid: str, sid: str) -> dict | None:
    with _conn() as c:
        _menage(c, rid)
        r = _une(c, rid, sid)
        if not r:
            return None
        s = _soiree(r)
        s["questions"] = [{**dict(q), "choix": json.loads(q["choix"])} for q in c.execute(
            "SELECT numero, texte, choix, bonne, reference FROM soiree_questions "
            "WHERE soiree_id=? ORDER BY numero", (sid,))]
        return s


def remplacer_questions(rid: str, sid: str, questions: list[dict]) -> bool:
    with _conn() as c:
        r = _une(c, rid, sid)
        if not r or r["statut"] != "brouillon":
            return False
        c.execute("DELETE FROM soiree_questions WHERE soiree_id=?", (sid,))
        c.executemany(
            "INSERT INTO soiree_questions (soiree_id, numero, texte, choix, bonne, reference) "
            "VALUES (?,?,?,?,?,?)",
            [(sid, n, q["texte"], json.dumps(q["choix"], ensure_ascii=False), q["bonne"], q["reference"])
             for n, q in enumerate(questions, 1)])
    return True


def ajouter_questions(rid: str, sid: str, questions: list[dict], maxi: int = 50) -> bool:
    """Ajoute à la FIN du brouillon tel qu'il est maintenant (False s'il a été lancé)."""
    with _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        r = _une(c, rid, sid)
        if not r or r["statut"] != "brouillon":
            return False
        n = c.execute("SELECT COUNT(*) FROM soiree_questions WHERE soiree_id=?", (sid,)).fetchone()[0]
        c.executemany(
            "INSERT INTO soiree_questions (soiree_id, numero, texte, choix, bonne, reference) "
            "VALUES (?,?,?,?,?,?)",
            [(sid, i, q["texte"], json.dumps(q["choix"], ensure_ascii=False), q["bonne"], q["reference"])
             for i, q in enumerate(questions[:max(0, maxi - n)], n + 1)])
    return True


def supprimer(rid: str, sid: str) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM soirees WHERE id=? AND restaurant_id=?", (sid, rid)).rowcount > 0


def en_cours(rid: str) -> dict | None:
    with _conn() as c:
        _menage(c, rid)
        r = c.execute("SELECT * FROM soirees WHERE restaurant_id=? AND statut='en_cours'", (rid,)).fetchone()
        return _soiree(r) if r else None


def derniere_terminee(rid: str, minutes: int = d.VISIBLE_MIN) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM soirees WHERE restaurant_id=? AND statut='terminee' AND lancee_le "
                      "IS NOT NULL AND terminee_le >= ? ORDER BY terminee_le DESC LIMIT 1",
                      (rid, _il_y_a(minutes=minutes))).fetchone()
        return _soiree(r) if r else None


# ── Animation ────────────────────────────────────────────────────
def lancer(rid: str, sid: str) -> str:
    """"ok" | "statut" (pas un brouillon) | "vide" | "occupe" (une autre soirée est en cours)."""
    with _conn() as c:
        _menage(c, rid)
        r = _une(c, rid, sid)
        if not r or r["statut"] != "brouillon":
            return "statut"
        if not c.execute("SELECT 1 FROM soiree_questions WHERE soiree_id=?", (sid,)).fetchone():
            return "vide"
        try:
            c.execute("UPDATE soirees SET statut='en_cours', lancee_le=? WHERE id=? AND statut='brouillon'",
                      (stockage._maintenant(), sid))
        except sqlite3.IntegrityError:
            return "occupe"
    return "ok"


def _noter(c, sid: str, question_no: int) -> None:
    c.execute("UPDATE soiree_reponses SET correcte = (choix = (SELECT bonne FROM soiree_questions "
              "WHERE soiree_id=? AND numero=?)) WHERE question_no=? AND participant_id IN "
              "(SELECT id FROM soiree_participants WHERE soiree_id=?)",
              (sid, question_no, question_no, sid))


def suivante(rid: str, sid: str, question_no: int) -> bool:
    """Ouvre la question suivante (termine après la dernière). False si l'écran qui demande est
    en retard (autre appui passé avant) ou si la question courante n'est pas révélée."""
    with _conn() as c:
        garde = ("id=? AND restaurant_id=? AND statut='en_cours' AND question_no=? AND phase!='ouverte'")
        cle = (sid, rid, question_no)
        total = c.execute("SELECT COUNT(*) FROM soiree_questions WHERE soiree_id=?", (sid,)).fetchone()[0]
        if question_no >= total:
            return c.execute(f"UPDATE soirees SET statut='terminee', terminee_le=? WHERE {garde}",
                             (stockage._maintenant(), *cle)).rowcount > 0
        return c.execute(f"UPDATE soirees SET question_no=question_no+1, phase='ouverte' WHERE {garde}",
                         cle).rowcount > 0


def reveler(rid: str, sid: str, question_no: int) -> bool:
    with _conn() as c:
        if not c.execute("UPDATE soirees SET phase='revelee' WHERE id=? AND restaurant_id=? AND "
                         "statut='en_cours' AND phase='ouverte' AND question_no=?",
                         (sid, rid, question_no)).rowcount:
            return False
        _noter(c, sid, question_no)
    return True


def terminer(rid: str, sid: str) -> bool:
    with _conn() as c:
        r = _une(c, rid, sid)
        if not r or r["statut"] != "en_cours":
            return False
        if r["phase"] == "ouverte":
            _noter(c, sid, r["question_no"])
        c.execute("UPDATE soirees SET statut='terminee', phase='revelee', terminee_le=? WHERE id=?",
                  (stockage._maintenant(), sid))
    return True


# ── Joueurs ──────────────────────────────────────────────────────
def participant(sid: str, pid: str | None = None, cle: str | None = None) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM soiree_participants WHERE soiree_id=? AND (id=? OR cle=?)",
                      (sid, pid, cle)).fetchone()
        return dict(r) if r else None


def inscrire(sid: str, cle: str, nom: str, table: dict, unique: bool) -> dict:
    """Crée le participant. `unique` : un nom déjà pris dans la soirée est suffixé."""
    with _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        deja = c.execute("SELECT * FROM soiree_participants WHERE soiree_id=? AND cle=?",
                         (sid, cle)).fetchone()
        if deja:
            return dict(deja)
        final, n = nom, 1
        if unique:
            pris = {r[0].lower() for r in c.execute(
                "SELECT nom FROM soiree_participants WHERE soiree_id=?", (sid,))}
            while final.lower() in pris:
                n += 1
                final = f"{nom} {n}"
        pid = stockage._id()
        c.execute("INSERT INTO soiree_participants (id, soiree_id, cle, nom, table_id, table_numero) "
                  "VALUES (?,?,?,?,?,?)", (pid, sid, cle, final, table["id"], str(table["numero"])))
        return {"id": pid, "soiree_id": sid, "cle": cle, "nom": final, "table_id": table["id"],
                "table_numero": str(table["numero"])}


def renommer(pid: str, nom: str) -> None:
    with _conn() as c:
        c.execute("UPDATE soiree_participants SET nom=? WHERE id=?", (nom, pid))


def repondre(sid: str, pid: str, question_no: int, choix: int) -> bool:
    """Enregistre (ou remplace) la réponse tant que CETTE question est ouverte."""
    with _conn() as c:
        return c.execute(
            "INSERT INTO soiree_reponses (participant_id, question_no, choix) "
            "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM soirees WHERE id=? AND statut='en_cours' "
            "AND phase='ouverte' AND question_no=?) "
            "ON CONFLICT (participant_id, question_no) DO UPDATE SET choix=excluded.choix",
            (pid, question_no, choix, sid, question_no)).rowcount > 0


def reponse(pid: str, question_no: int) -> int | None:
    with _conn() as c:
        r = c.execute("SELECT choix FROM soiree_reponses WHERE participant_id=? AND question_no=?",
                      (pid, question_no)).fetchone()
        return r["choix"] if r else None


def nb_reponses(sid: str, question_no: int) -> int:
    with _conn() as c:
        return c.execute("SELECT COUNT(*) FROM soiree_reponses r JOIN soiree_participants p "
                         "ON p.id=r.participant_id WHERE p.soiree_id=? AND r.question_no=?",
                         (sid, question_no)).fetchone()[0]


def classement(sid: str) -> list[dict]:
    with _conn() as c:
        participants = [dict(r) for r in c.execute(
            "SELECT id, nom, table_numero FROM soiree_participants WHERE soiree_id=?", (sid,))]
        reponses = [dict(r) for r in c.execute(
            "SELECT participant_id, correcte FROM soiree_reponses WHERE participant_id IN "
            "(SELECT id FROM soiree_participants WHERE soiree_id=?)", (sid,))]
    return d.classement(participants, reponses)
