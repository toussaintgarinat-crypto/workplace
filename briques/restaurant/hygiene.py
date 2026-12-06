"""S284 — module Hygiène (HACCP) : stockage + alertes. Tout est cloisonné par `restaurant_id`
(le contrôle de propriété est fait par la route avant d'appeler ici).

Alertes : un e-mail au patron (brique mail) pour un relevé hors plage, un relevé en retard, un
lot périmé ou proche de sa DLC — UNE fois par objet et par jour (table hy_alertes). Jamais de
faux envoi : sans brique mail configurée, l'alerte reste visible dans l'écran Hygiène."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import hygiene_domaine as hd
import rappels
import stockage
from stockage import _conn, _id, _maintenant


def _local(c, rid: str) -> datetime:
    r = c.execute("SELECT vente_cfg FROM restaurants WHERE id=?", (rid,)).fetchone()
    try:
        fuseau = json.loads((r["vente_cfg"] if r else None) or "{}").get("fuseau") or "Europe/Paris"
        return datetime.now(ZoneInfo(fuseau))
    except Exception:                                  # noqa: BLE001
        return datetime.now(timezone.utc)


def _d(r) -> dict:
    return dict(r)


# ── Appareils ────────────────────────────────────────────────────
def creer_appareil(rid: str, brut: dict) -> dict | None:
    a = hd.normaliser_appareil(brut)
    if not a:
        return None
    aid = _id()
    with _conn() as c:
        c.execute("INSERT INTO hy_appareils (id, restaurant_id, nom, type, temp_min, temp_max, "
                  "frequence_h, cree_le) VALUES (?,?,?,?,?,?,?,?)",
                  (aid, rid, a["nom"], a["type"], a["temp_min"], a["temp_max"], a["frequence_h"], _maintenant()))
    return {"id": aid, **a, "actif": True}


def lister_appareils(rid: str, actifs_seuls: bool = True) -> list:
    with _conn() as c:
        rows = c.execute("SELECT * FROM hy_appareils WHERE restaurant_id=?" + (" AND actif=1" if actifs_seuls else "")
                         + " ORDER BY nom", (rid,)).fetchall()
    return [{**_d(r), "actif": bool(r["actif"])} for r in rows]


def maj_appareil(rid: str, aid: str, brut: dict) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM hy_appareils WHERE id=? AND restaurant_id=?", (aid, rid)).fetchone()
        if not r:
            return None
        fusion = {**_d(r), **{k: v for k, v in (brut or {}).items() if k in ("nom", "type", "temp_min", "temp_max", "frequence_h")}}
        a = hd.normaliser_appareil(fusion)
        if not a:
            return None
        actif = r["actif"] if "actif" not in (brut or {}) else (1 if brut["actif"] else 0)
        c.execute("UPDATE hy_appareils SET nom=?, type=?, temp_min=?, temp_max=?, frequence_h=?, actif=? WHERE id=?",
                  (a["nom"], a["type"], a["temp_min"], a["temp_max"], a["frequence_h"], actif, aid))
    return {"id": aid, **a, "actif": bool(actif)}


# ── Relevés de température ───────────────────────────────────────
def enregistrer_releve(rid: str, aid: str, valeur, par: str = "", action: str = "") -> dict | None:
    """None si appareil inconnu/inactif ou valeur illisible. Un relevé hors plage est TOUJOURS
    enregistré (c'est la preuve), avec l'action corrective si elle est fournie."""
    with _conn() as c:
        ap = c.execute("SELECT * FROM hy_appareils WHERE id=? AND restaurant_id=? AND actif=1", (aid, rid)).fetchone()
        if not ap:
            return None
        ok = hd.releve_conforme(_d(ap), valeur)
        if ok is None:
            return None
        v = hd._reel(valeur)
        rel = {"id": _id(), "appareil_id": aid, "appareil_nom": ap["nom"], "valeur": v, "conforme": ok,
               "par": (par or "").strip()[:60], "action_corrective": (action or "").strip()[:300],
               "cree_le": _maintenant()}
        c.execute("INSERT INTO hy_releves (id, restaurant_id, appareil_id, appareil_nom, valeur, conforme, par, "
                  "action_corrective, cree_le) VALUES (?,?,?,?,?,?,?,?,?)",
                  (rel["id"], rid, aid, ap["nom"], v, 1 if ok else 0, rel["par"], rel["action_corrective"], rel["cree_le"]))
    return rel


# ── Plan de nettoyage ────────────────────────────────────────────
def creer_tache(rid: str, brut: dict) -> dict | None:
    t = hd.normaliser_tache(brut)
    if not t:
        return None
    tid = _id()
    with _conn() as c:
        c.execute("INSERT INTO hy_taches (id, restaurant_id, nom, zone, frequence, cree_le) VALUES (?,?,?,?,?,?)",
                  (tid, rid, t["nom"], t["zone"], t["frequence"], _maintenant()))
    return {"id": tid, **t, "actif": True}


def lister_taches(rid: str, actives_seules: bool = True) -> list:
    with _conn() as c:
        rows = c.execute("SELECT * FROM hy_taches WHERE restaurant_id=?" + (" AND actif=1" if actives_seules else "")
                         + " ORDER BY frequence, nom", (rid,)).fetchall()
    return [{**_d(r), "actif": bool(r["actif"])} for r in rows]


def desactiver_tache(rid: str, tid: str) -> bool:
    with _conn() as c:
        return c.execute("UPDATE hy_taches SET actif=0 WHERE id=? AND restaurant_id=?", (tid, rid)).rowcount > 0


def desactiver_appareil(rid: str, aid: str) -> bool:
    with _conn() as c:
        return c.execute("UPDATE hy_appareils SET actif=0 WHERE id=? AND restaurant_id=?", (aid, rid)).rowcount > 0


def cocher_nettoyage(rid: str, tid: str, par: str = "", note: str = "") -> dict | None:
    with _conn() as c:
        t = c.execute("SELECT * FROM hy_taches WHERE id=? AND restaurant_id=? AND actif=1", (tid, rid)).fetchone()
        if not t:
            return None
        n = {"id": _id(), "tache_id": tid, "tache_nom": t["nom"], "par": (par or "").strip()[:60],
             "note": (note or "").strip()[:300], "cree_le": _maintenant()}
        c.execute("INSERT INTO hy_nettoyages (id, restaurant_id, tache_id, tache_nom, par, note, cree_le) "
                  "VALUES (?,?,?,?,?,?,?)", (n["id"], rid, tid, t["nom"], n["par"], n["note"], n["cree_le"]))
    return n


# ── Lots / DLC ───────────────────────────────────────────────────
def _lot(r) -> dict:
    d = _d(r)
    d["lu_par_ia"] = bool(d["lu_par_ia"])
    return d


def creer_lot(rid: str, brut: dict, par: str = "", lu_par_ia: bool = False) -> dict | None:
    l = hd.normaliser_lot(brut)
    if not l:
        return None
    lid = _id()
    with _conn() as c:
        c.execute("INSERT INTO hy_lots (id, restaurant_id, produit, fournisseur, numero_lot, origine, quantite, dlc, "
                  "jours_apres_ouverture, par, lu_par_ia, recu_le) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (lid, rid, l["produit"], l["fournisseur"], l["numero_lot"], l["origine"], l["quantite"], l["dlc"],
                   l["jours_apres_ouverture"], (par or "").strip()[:60], 1 if lu_par_ia else 0, _maintenant()))
        return _lot(c.execute("SELECT * FROM hy_lots WHERE id=?", (lid,)).fetchone())


def lister_lots(rid: str, statut: str = "", limite: int = 300) -> list:
    with _conn() as c:
        sql, args = "SELECT * FROM hy_lots WHERE restaurant_id=?", [rid]
        if statut in hd.STATUTS_LOT:
            sql += " AND statut=?"
            args.append(statut)
        rows = c.execute(sql + " ORDER BY recu_le DESC LIMIT ?", (*args, max(1, min(limite, 1000)))).fetchall()
    return [_lot(r) for r in rows]


def ouvrir_lot(rid: str, lid: str, jours=None) -> dict | None:
    """Ouverture : calcule la DLC après ouverture (jamais au-delà de la DLC d'origine)."""
    with _conn() as c:
        r = c.execute("SELECT * FROM hy_lots WHERE id=? AND restaurant_id=? AND statut='en_stock'", (lid, rid)).fetchone()
        if not r:
            return None
        n = jours if jours not in (None, "") else r["jours_apres_ouverture"]
        aujourdhui = _local(c, rid).date()
        dlc_o = hd.dlc_ouverture(r["dlc"], aujourdhui, n) if n not in (None, "") else None
        c.execute("UPDATE hy_lots SET statut='ouvert', ouvert_le=?, dlc_ouverture=?, jours_apres_ouverture=? WHERE id=?",
                  (aujourdhui.isoformat(), dlc_o, None if n in (None, "") else int(n), lid))
        return _lot(c.execute("SELECT * FROM hy_lots WHERE id=?", (lid,)).fetchone())


def clore_lot(rid: str, lid: str, statut: str) -> dict | None:
    if statut not in ("consomme", "jete"):
        return None
    with _conn() as c:
        if not c.execute("UPDATE hy_lots SET statut=?, cloture_le=? WHERE id=? AND restaurant_id=? "
                         "AND statut IN ('en_stock','ouvert')", (statut, _maintenant(), lid, rid)).rowcount:
            return None
        return _lot(c.execute("SELECT * FROM hy_lots WHERE id=?", (lid,)).fetchone())


# ── Vue « aujourd'hui » + alertes ────────────────────────────────
def aujourdhui(rid: str) -> dict:
    """Ce qu'il faut faire / surveiller MAINTENANT : relevés dus, nettoyages dus, lots à risque."""
    with _conn() as c:
        loc = _local(c, rid)
        dern_rel = {r["appareil_id"]: r for r in c.execute(
            "SELECT appareil_id, valeur, conforme, MAX(cree_le) AS cree_le FROM hy_releves "
            "WHERE restaurant_id=? GROUP BY appareil_id", (rid,))}
        dern_net = {r["tache_id"]: r["cree_le"] for r in c.execute(
            "SELECT tache_id, MAX(cree_le) AS cree_le FROM hy_nettoyages WHERE restaurant_id=? GROUP BY tache_id", (rid,))}
    appareils = []
    for a in lister_appareils(rid):
        d = dern_rel.get(a["id"])
        appareils.append({**a, "dernier": ({"valeur": d["valeur"], "conforme": bool(d["conforme"]), "cree_le": d["cree_le"]} if d else None),
                          "du": hd.releve_du(a, d["cree_le"] if d else None, loc)})
    taches = [{**t, "derniere": dern_net.get(t["id"]), "due": hd.tache_due(t, dern_net.get(t["id"]), loc)}
              for t in lister_taches(rid)]
    lots = []
    for l in lister_lots(rid):
        if l["statut"] in ("en_stock", "ouvert"):
            e = hd.etat_dlc(l, loc.date())
            if e in ("perime", "bientot"):
                lots.append({**l, "etat": e, "dlc_effective": hd.dlc_effective(l)})
    return {"appareils": appareils, "taches": taches, "lots_a_risque": lots}


def _email_patron(rid: str) -> str:
    with _conn() as c:
        r = c.execute("SELECT c.email FROM comptes c JOIN restaurants r ON r.compte_id=c.id WHERE r.id=?", (rid,)).fetchone()
    return (r["email"] if r else "") or ""


def _prendre_alerte(rid: str, cle: str, texte: str) -> bool:
    """Réserve l'alerte (une seule fois par clé). Vrai si c'est la première."""
    with _conn() as c:
        return c.execute("INSERT OR IGNORE INTO hy_alertes (cle, restaurant_id, texte, cree_le) VALUES (?,?,?,?)",
                         (cle, rid, texte, _maintenant())).rowcount > 0


def _noter_resultat(cle: str, resultat: str) -> None:
    with _conn() as c:
        c.execute("UPDATE hy_alertes SET resultat=? WHERE cle=?", (resultat, cle))


def alertes_du_jour(rid: str) -> list[str]:
    """Textes des alertes actuelles (non envoyées ici) : relevés non conformes du jour, relevés en
    retard, lots périmés / proches de la DLC."""
    out = []
    v = aujourdhui(rid)
    for a in v["appareils"]:
        if a["du"]:
            out.append(f"Relevé en retard : {a['nom']} (toutes les {a['frequence_h']} h).")
        if a["dernier"] and not a["dernier"]["conforme"]:
            out.append(f"Température hors plage : {a['nom']} = {a['dernier']['valeur']} °C "
                       f"(plage {a['temp_min']} à {a['temp_max']} °C).")
    for l in v["lots_a_risque"]:
        out.append(("PÉRIMÉ" if l["etat"] == "perime" else "DLC proche") + f" : {l['produit']} (lot {l['numero_lot'] or '—'}), DLC {l['dlc_effective']}.")
    return out


def envoyer_alertes(rid: str, nom_resto: str = "") -> int:
    """Un tour d'alertes pour un restaurant : mail au patron, une fois par objet et par jour.
    Renvoie le nombre d'alertes réellement tentées."""
    jour = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    nouvelles = []
    for texte in alertes_du_jour(rid):
        cle = f"{rid}|{jour}|{hashlib.sha1(texte.encode()).hexdigest()[:12]}"
        if _prendre_alerte(rid, cle, texte):
            nouvelles.append((cle, texte))
    if not nouvelles:
        return 0
    res = rappels.envoyer_mail(_email_patron(rid), f"{nom_resto or 'Restaurant'} — alertes hygiène",
                               "Alertes hygiène :\n- " + "\n- ".join(t for _, t in nouvelles))
    for cle, _ in nouvelles:
        _noter_resultat(cle, res)
    return len(nouvelles)


# ── Export (dossier de contrôle) ─────────────────────────────────
def exporter(rid: str, du: str | None, au: str | None) -> dict:
    """Tout l'historique entre deux dates (AAAA-MM-JJ, bornes incluses)."""
    d0, d1 = hd.date_iso(du) or "0000-01-01", hd.date_iso(au) or "9999-12-31"
    borne = (d0, d1 + "￿")
    with _conn() as c:
        nom = (c.execute("SELECT nom FROM restaurants WHERE id=?", (rid,)).fetchone() or {"nom": ""})["nom"]
        rel = [_d(r) for r in c.execute("SELECT * FROM hy_releves WHERE restaurant_id=? AND cree_le>=? AND cree_le<=? "
                                         "ORDER BY cree_le", (rid, *borne))]
        net = [_d(r) for r in c.execute("SELECT * FROM hy_nettoyages WHERE restaurant_id=? AND cree_le>=? AND cree_le<=? "
                                         "ORDER BY cree_le", (rid, *borne))]
        lots = [_lot(r) for r in c.execute("SELECT * FROM hy_lots WHERE restaurant_id=? AND recu_le>=? AND recu_le<=? "
                                            "ORDER BY recu_le", (rid, *borne))]
    return {"restaurant": nom, "du": d0 if du else "", "au": d1 if au else "", "genere_le": _maintenant(),
            "releves": rel, "nettoyages": net, "lots": lots}
