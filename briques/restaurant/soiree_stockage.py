"""S292 — stockage des soirées à thème (même base que la brique, cloisonné par restaurant)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import soiree_domaine as d
import stockage


def _conn() -> sqlite3.Connection:
    c = stockage._conn()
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
    return c


def _il_y_a(**delta) -> str:
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


def _menage(c, rid: str) -> None:
    """Fait à la lecture : clôt les soirées oubliées, efface celles de plus de 12 mois."""
    c.execute("UPDATE soirees SET statut='terminee', terminee_le=? "
              "WHERE restaurant_id=? AND statut='en_cours' AND lancee_le < ?",
              (stockage._maintenant(), rid, _il_y_a(hours=d.EXPIRATION_H)))
    c.execute("DELETE FROM soirees WHERE restaurant_id=? AND COALESCE(terminee_le, cree_le) < ?",
              (rid, _il_y_a(days=d.CONSERVATION_J)))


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
