"""Approvisionnement (S271) : fournisseurs, produits, recettes, mouvements, suggestions, bons.

Tout est cloisonné par compte propriétaire (`_possede`) : un resto d'autrui est invisible (None).
La consommation provient des commandes (hook `stockage._consommer_recette`)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import appro_domaine as ad
from stockage import _conn, _id, _maintenant, _possede


def _t(c, compte_id, rid) -> bool:
    return _possede(c, compte_id, rid)


# ── Fournisseurs ─────────────────────────────────────────────────
def _four(r) -> dict:
    return {k: r[k] for k in ("id", "nom", "contact", "email", "telephone", "delai_jours",
                              "jours_couverture", "note")}


def _champs_four(ch: dict, base: dict) -> dict:
    d = dict(base)
    for k in ("nom", "contact", "email", "telephone", "note"):
        if ch.get(k) is not None:
            d[k] = str(ch[k]).strip()[:200]
    for k, mini, maxi in (("delai_jours", 0, 60), ("jours_couverture", 1, 60)):
        if ch.get(k) is not None:
            d[k] = int(ad.nombre(ch[k], d[k], mini, maxi))
    return d


def creer_fournisseur(compte_id, rid, ch: dict) -> dict | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        d = _champs_four(ch, {"nom": "", "contact": "", "email": "", "telephone": "", "note": "",
                              "delai_jours": 2, "jours_couverture": ad.JOURS_COUVERTURE_DEFAUT})
        if not d["nom"]:
            raise ValueError("Nom du fournisseur requis.")
        fid = _id()
        c.execute("INSERT INTO fournisseurs (id, restaurant_id, nom, contact, email, telephone, "
                  "delai_jours, jours_couverture, note, cree_le) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (fid, rid, d["nom"], d["contact"], d["email"], d["telephone"], d["delai_jours"],
                   d["jours_couverture"], d["note"], _maintenant()))
    return {"id": fid, **d}


def lister_fournisseurs(compte_id, rid) -> list | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        return [_four(r) for r in c.execute(
            "SELECT * FROM fournisseurs WHERE restaurant_id=? ORDER BY nom COLLATE NOCASE", (rid,))]


def maj_fournisseur(compte_id, rid, fid, ch: dict) -> dict | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        r = c.execute("SELECT * FROM fournisseurs WHERE id=? AND restaurant_id=?", (fid, rid)).fetchone()
        if not r:
            return None
        d = _champs_four(ch, _four(r))
        if not d["nom"]:
            raise ValueError("Nom du fournisseur requis.")
        c.execute("UPDATE fournisseurs SET nom=?, contact=?, email=?, telephone=?, delai_jours=?, "
                  "jours_couverture=?, note=? WHERE id=?",
                  (d["nom"], d["contact"], d["email"], d["telephone"], d["delai_jours"],
                   d["jours_couverture"], d["note"], fid))
    return {**d, "id": fid}


def supprimer_fournisseur(compte_id, rid, fid) -> bool:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return False
        cur = c.execute("DELETE FROM fournisseurs WHERE id=? AND restaurant_id=?", (fid, rid))
        c.execute("UPDATE produits SET fournisseur_id=NULL WHERE fournisseur_id=? AND restaurant_id=?",
                  (fid, rid))
    return cur.rowcount > 0


# ── Produits ─────────────────────────────────────────────────────
def _prod(r) -> dict:
    return {"id": r["id"], "nom": r["nom"], "unite": r["unite"], "stock": r["stock"],
            "seuil": r["seuil"], "lot": r["lot"], "fournisseur_id": r["fournisseur_id"]}


def _fournisseur_valide(c, rid, fid):
    if not fid:
        return None
    ok = c.execute("SELECT 1 FROM fournisseurs WHERE id=? AND restaurant_id=?", (fid, rid)).fetchone()
    if not ok:
        raise ValueError("Fournisseur inconnu.")
    return fid


def creer_produit(compte_id, rid, ch: dict) -> dict | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        nom = str(ch.get("nom") or "").strip()[:120]
        if not nom:
            raise ValueError("Nom du produit requis.")
        pid = _id()
        fid = _fournisseur_valide(c, rid, ch.get("fournisseur_id"))
        stock = ad.nombre(ch.get("stock"), 0.0, mini=-1e9)
        c.execute("INSERT INTO produits (id, restaurant_id, nom, unite, stock, seuil, lot, "
                  "fournisseur_id, cree_le) VALUES (?,?,?,?,?,?,?,?,?)",
                  (pid, rid, nom, ad.normaliser_unite(ch.get("unite") or "kg"), stock,
                   ad.nombre(ch.get("seuil")), ad.nombre(ch.get("lot")), fid, _maintenant()))
        if stock:
            _mvt(c, rid, pid, stock, "inventaire")
        return _prod(c.execute("SELECT * FROM produits WHERE id=?", (pid,)).fetchone())


def _mvt(c, rid, pid, delta, motif, ref=None):
    c.execute("INSERT INTO mouvements (id, restaurant_id, produit_id, delta, motif, ref, cree_le) "
              "VALUES (?,?,?,?,?,?,?)", (_id(), rid, pid, delta, motif, ref, _maintenant()))


def lister_produits(compte_id, rid, jours: int = ad.FENETRE_CONSO_JOURS) -> list | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        conso = _conso(c, rid, jours)
        out = []
        for r in c.execute("SELECT * FROM produits WHERE restaurant_id=? ORDER BY nom COLLATE NOCASE", (rid,)):
            d = _prod(r)
            d["conso_jour"] = round(conso.get(r["id"], 0.0) / max(1, jours), 3)
            d["alerte"] = d["stock"] <= d["seuil"] and (d["seuil"] > 0 or d["conso_jour"] > 0)
            out.append(d)
        return out


def maj_produit(compte_id, rid, pid, ch: dict) -> dict | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        r = c.execute("SELECT * FROM produits WHERE id=? AND restaurant_id=?", (pid, rid)).fetchone()
        if not r:
            return None
        d = _prod(r)
        if ch.get("nom") is not None and str(ch["nom"]).strip():
            d["nom"] = str(ch["nom"]).strip()[:120]
        if ch.get("unite") is not None:
            d["unite"] = ad.normaliser_unite(ch["unite"])
        if ch.get("seuil") is not None:
            d["seuil"] = ad.nombre(ch["seuil"], d["seuil"])
        if ch.get("lot") is not None:
            d["lot"] = ad.nombre(ch["lot"], d["lot"])
        if "fournisseur_id" in ch:
            d["fournisseur_id"] = _fournisseur_valide(c, rid, ch["fournisseur_id"])
        c.execute("UPDATE produits SET nom=?, unite=?, seuil=?, lot=?, fournisseur_id=? WHERE id=?",
                  (d["nom"], d["unite"], d["seuil"], d["lot"], d["fournisseur_id"], pid))
    return d


def supprimer_produit(compte_id, rid, pid) -> bool:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return False
        cur = c.execute("DELETE FROM produits WHERE id=? AND restaurant_id=?", (pid, rid))
        c.execute("DELETE FROM recettes WHERE produit_id=?", (pid,))
        c.execute("DELETE FROM mouvements WHERE produit_id=?", (pid,))
    return cur.rowcount > 0


def mouvement(compte_id, rid, pid, motif: str, quantite: float) -> dict | None:
    """reception (+q), perte (−q), inventaire (le stock DEVIENT q ; l'écart est tracé)."""
    if motif not in ("reception", "perte", "inventaire"):
        raise ValueError("Motif invalide.")
    q = ad.nombre(quantite, 0.0, mini=0.0)
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        r = c.execute("SELECT stock FROM produits WHERE id=? AND restaurant_id=?", (pid, rid)).fetchone()
        if not r:
            return None
        delta = {"reception": q, "perte": -q, "inventaire": round(q - r["stock"], 4)}[motif]
        c.execute("UPDATE produits SET stock = ROUND(stock + ?, 4) WHERE id=?", (delta, pid))
        _mvt(c, rid, pid, delta, motif)
        return _prod(c.execute("SELECT * FROM produits WHERE id=?", (pid,)).fetchone())


# ── Recettes ─────────────────────────────────────────────────────
def lire_recette(compte_id, rid, plat_id) -> list | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        if not c.execute("SELECT 1 FROM plats WHERE id=? AND restaurant_id=?", (plat_id, rid)).fetchone():
            return None
        return [dict(r) for r in c.execute(
            "SELECT r.produit_id, r.quantite, p.nom, p.unite FROM recettes r "
            "JOIN produits p ON p.id=r.produit_id WHERE r.plat_id=? ORDER BY p.nom", (plat_id,))]


def definir_recette(compte_id, rid, plat_id, lignes: list) -> list | None:
    """Remplace la recette d'un plat (quantité PAR PORTION, dans l'unité du produit)."""
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        if not c.execute("SELECT 1 FROM plats WHERE id=? AND restaurant_id=?", (plat_id, rid)).fetchone():
            return None
        propres = {}
        for l in lignes:
            q = ad.nombre(l.get("quantite"), 0.0)
            ok = c.execute("SELECT 1 FROM produits WHERE id=? AND restaurant_id=?",
                           (l.get("produit_id"), rid)).fetchone()
            if not ok:
                raise ValueError("Produit inconnu dans la recette.")
            if q > 0:
                propres[l["produit_id"]] = q
        c.execute("DELETE FROM recettes WHERE plat_id=?", (plat_id,))
        for pid, q in propres.items():
            c.execute("INSERT INTO recettes (plat_id, produit_id, quantite) VALUES (?,?,?)",
                      (plat_id, pid, q))
    return lire_recette(compte_id, rid, plat_id)


# ── Consommation et suggestions ──────────────────────────────────
def _conso(c, rid, jours: int) -> dict:
    """Consommation par produit sur les `jours` derniers jours (ventes uniquement, nette des
    restitutions déjà retirées)."""
    depuis = (datetime.now(timezone.utc) - timedelta(days=jours)).isoformat()
    return {r["produit_id"]: r["q"] for r in c.execute(
        "SELECT produit_id, -SUM(delta) AS q FROM mouvements "
        "WHERE restaurant_id=? AND motif='vente' AND cree_le>=? GROUP BY produit_id", (rid, depuis))}


def suggestions(compte_id, rid, jours: int = ad.FENETRE_CONSO_JOURS) -> dict | None:
    """Propositions de commande, groupées par fournisseur (+ produits à réapprovisionner sans
    fournisseur). Rien n'est commandé : le restaurateur ajuste puis valide."""
    jours = int(ad.nombre(jours, ad.FENETRE_CONSO_JOURS, 1, 90))
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        conso = _conso(c, rid, jours)
        fours = {r["id"]: _four(r) for r in c.execute(
            "SELECT * FROM fournisseurs WHERE restaurant_id=?", (rid,))}
        groupes: dict = {}
        sans = []
        for r in c.execute("SELECT * FROM produits WHERE restaurant_id=? ORDER BY nom COLLATE NOCASE", (rid,)):
            p = _prod(r)
            f = fours.get(p["fournisseur_id"])
            s = ad.suggerer(p, conso.get(p["id"], 0.0) / jours,
                            f["jours_couverture"] if f else ad.JOURS_COUVERTURE_DEFAUT,
                            f["delai_jours"] if f else 0)
            if not s:
                continue
            if f:
                groupes.setdefault(f["id"], {"fournisseur": f, "lignes": []})["lignes"].append(s)
            else:
                sans.append(s)
    return {"jours": jours, "fournisseurs": list(groupes.values()), "sans_fournisseur": sans}


# ── Bons de commande ─────────────────────────────────────────────
def _bon(r, c=None) -> dict:
    return {"id": r["id"], "numero": r["numero"], "statut": r["statut"], "fournisseur_id": r["fournisseur_id"],
            "lignes": json.loads(r["lignes"]), "note": r["note"], "cree_le": r["cree_le"]}


def creer_bon(compte_id, rid, fournisseur_id, lignes: list, note: str = "") -> dict | None:
    """Valide une commande fournisseur (lignes ajustées par le restaurateur). Snapshot des
    noms/unités. Ne touche PAS au stock : il augmente à la réception."""
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        f = c.execute("SELECT * FROM fournisseurs WHERE id=? AND restaurant_id=?",
                      (fournisseur_id, rid)).fetchone()
        if not f:
            raise ValueError("Fournisseur inconnu.")
        snap = []
        for l in lignes:
            q = ad.nombre(l.get("quantite"), 0.0)
            p = c.execute("SELECT * FROM produits WHERE id=? AND restaurant_id=?",
                          (l.get("produit_id"), rid)).fetchone()
            if not p:
                raise ValueError("Produit inconnu dans la commande.")
            if q > 0:
                snap.append({"produit_id": p["id"], "nom": p["nom"], "unite": p["unite"], "quantite": q})
        if not snap:
            raise ValueError("Commande vide.")
        numero = c.execute("SELECT COALESCE(MAX(numero),0)+1 AS n FROM bons WHERE restaurant_id=?",
                           (rid,)).fetchone()["n"]
        bid, maintenant = _id(), _maintenant()
        c.execute("INSERT INTO bons (id, restaurant_id, fournisseur_id, numero, statut, lignes, note, "
                  "cree_le, maj_le) VALUES (?,?,?,?,?,?,?,?,?)",
                  (bid, rid, fournisseur_id, numero, "validee", json.dumps(snap, ensure_ascii=False),
                   str(note or "").strip()[:300], maintenant, maintenant))
        return _bon(c.execute("SELECT * FROM bons WHERE id=?", (bid,)).fetchone())


def lister_bons(compte_id, rid) -> list | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        noms = {r["id"]: r["nom"] for r in c.execute("SELECT id, nom FROM fournisseurs WHERE restaurant_id=?", (rid,))}
        out = []
        for r in c.execute("SELECT * FROM bons WHERE restaurant_id=? ORDER BY numero DESC LIMIT 100", (rid,)):
            d = _bon(r)
            d["fournisseur"] = noms.get(r["fournisseur_id"], "(supprimé)")
            out.append(d)
        return out


def lire_bon(compte_id, rid, bid) -> dict | None:
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        r = c.execute("SELECT * FROM bons WHERE id=? AND restaurant_id=?", (bid, rid)).fetchone()
        if not r:
            return None
        d = _bon(r)
        f = c.execute("SELECT * FROM fournisseurs WHERE id=?", (r["fournisseur_id"],)).fetchone()
        d["fournisseur"] = _four(f) if f else {"id": None, "nom": "(supprimé)", "contact": "", "email": "",
                                                "telephone": "", "note": "", "delai_jours": 0, "jours_couverture": 7}
        return d


def changer_statut_bon(compte_id, rid, bid, statut: str) -> dict | None:
    """validee → recue (le stock augmente des quantités commandées, une seule fois) ou annulee."""
    if statut not in ("recue", "annulee"):
        raise ValueError("Statut invalide.")
    with _conn() as c:
        if not _t(c, compte_id, rid):
            return None
        r = c.execute("SELECT * FROM bons WHERE id=? AND restaurant_id=?", (bid, rid)).fetchone()
        if not r:
            return None
        if r["statut"] != "validee":
            raise ValueError("Cette commande est déjà clôturée.")
        if statut == "recue":
            for l in json.loads(r["lignes"]):
                cur = c.execute("UPDATE produits SET stock = ROUND(stock + ?, 4) WHERE id=? AND restaurant_id=?",
                                (l["quantite"], l["produit_id"], rid))
                if cur.rowcount:
                    _mvt(c, rid, l["produit_id"], l["quantite"], "reception", ref=bid)
        c.execute("UPDATE bons SET statut=?, maj_le=? WHERE id=?", (statut, _maintenant(), bid))
        return _bon(c.execute("SELECT * FROM bons WHERE id=?", (bid,)).fetchone())
