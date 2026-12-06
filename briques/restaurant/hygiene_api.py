"""S284 — routes du module Hygiène. Montées par main.py (`app.include_router`).

Droits : le PATRON règle (appareils, plan de nettoyage, export, dossier). L'ÉQUIPE (cuisinier,
barman, serveur) saisit : relevés, nettoyages, lots (liste blanche dans domaine._PERMISSIONS)."""
from __future__ import annotations

import base64
import csv
import html
import io
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

import carte_ia
import hygiene
import hygiene_domaine as hd


class AppareilIn(BaseModel):
    nom: str = ""
    type: str = "frigo"
    temp_min: Optional[float] = None
    temp_max: Optional[float] = None
    frequence_h: Optional[int] = None


class AppareilMaj(BaseModel):
    nom: Optional[str] = None
    type: Optional[str] = None
    temp_min: Optional[float] = None
    temp_max: Optional[float] = None
    frequence_h: Optional[int] = None


class ReleveIn(BaseModel):
    appareil_id: str
    valeur: float
    par: str = ""
    action_corrective: str = ""


class TacheIn(BaseModel):
    nom: str = ""
    zone: str = ""
    frequence: str = "quotidien"


class NettoyageIn(BaseModel):
    tache_id: str
    par: str = ""
    note: str = ""


class LotIn(BaseModel):
    produit: str = ""
    fournisseur: str = ""
    numero_lot: str = ""
    origine: str = ""
    quantite: str = ""
    dlc: Optional[str] = None
    jours_apres_ouverture: Optional[int] = None
    par: str = ""
    lu_par_ia: bool = False


class OuvertureIn(BaseModel):
    jours_apres_ouverture: Optional[int] = None


class ClotureIn(BaseModel):
    statut: str


class PhotoIn(BaseModel):
    contenu_base64: str = ""
    nom_fichier: str = "etiquette.jpg"


_PROMPT_ETIQUETTE = (
    "Tu lis le texte OCR d'une ÉTIQUETTE de produit alimentaire (réception fournisseur). Extrais "
    "UNIQUEMENT ce qui est écrit, sans rien inventer : produit, fournisseur, numero_lot, origine, "
    "dlc (date limite, format AAAA-MM-JJ). Champ absent = chaîne vide. Réponds par UN objet JSON "
    '{"produit":"","fournisseur":"","numero_lot":"","origine":"","dlc":""} sans texte autour.')


def _objet_json(brut: str) -> dict | None:
    import json
    m = re.search(r"\{.*\}", brut or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _csv(donnees: dict) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["# Dossier hygiène", donnees["restaurant"], donnees["du"], donnees["au"], donnees["genere_le"]])
    w.writerow(["RELEVÉS DE TEMPÉRATURE"])
    w.writerow(["date", "appareil", "valeur_C", "conforme", "par", "action_corrective"])
    for r in donnees["releves"]:
        w.writerow([r["cree_le"], r["appareil_nom"], r["valeur"], "oui" if r["conforme"] else "NON", r["par"], r["action_corrective"]])
    w.writerow([])
    w.writerow(["NETTOYAGES"])
    w.writerow(["date", "tâche", "par", "note"])
    for n in donnees["nettoyages"]:
        w.writerow([n["cree_le"], n["tache_nom"], n["par"], n["note"]])
    w.writerow([])
    w.writerow(["LOTS / TRAÇABILITÉ"])
    w.writerow(["reçu_le", "produit", "fournisseur", "lot", "origine", "quantité", "DLC", "ouvert_le", "DLC_ouverture", "statut", "lu_par_ia", "par"])
    for l in donnees["lots"]:
        w.writerow([l["recu_le"], l["produit"], l["fournisseur"], l["numero_lot"], l["origine"], l["quantite"], l["dlc"] or "",
                    l["ouvert_le"] or "", l["dlc_ouverture"] or "", l["statut"], "oui" if l["lu_par_ia"] else "non", l["par"]])
    return out.getvalue()


def _html(donnees: dict) -> str:
    e = lambda v: html.escape(str(v if v is not None else ""))
    def table(titre, tetes, lignes):
        corps = "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in l) + "</tr>" for l in lignes) or f'<tr><td colspan="{len(tetes)}">—</td></tr>'
        return f"<h2>{e(titre)}</h2><table><tr>{''.join(f'<th>{e(t)}</th>' for t in tetes)}</tr>{corps}</table>"
    return ("<!doctype html><html lang='fr'><meta charset='utf-8'><title>Dossier hygiène</title>"
            "<style>body{font:13px sans-serif;margin:24px}table{border-collapse:collapse;width:100%;margin-bottom:18px}"
            "th,td{border:1px solid #999;padding:4px 6px;text-align:left}th{background:#eee}.non{color:#b00;font-weight:700}"
            "@media print{button{display:none}}</style>"
            f"<button onclick='print()'>Imprimer / PDF</button><h1>Dossier hygiène — {e(donnees['restaurant'])}</h1>"
            f"<p>Période : {e(donnees['du'] or 'début')} → {e(donnees['au'] or 'aujourd’hui')} · généré le {e(donnees['genere_le'])}</p>"
            "<p><i>Journal de suivi tenu par l'exploitant. Ce document n'atteste pas à lui seul la conformité réglementaire.</i></p>"
            + table("Relevés de température", ["Date", "Appareil", "°C", "Conforme", "Par", "Action corrective"],
                    [[r["cree_le"], r["appareil_nom"], r["valeur"], "oui" if r["conforme"] else "NON", r["par"], r["action_corrective"]] for r in donnees["releves"]])
            + table("Nettoyages", ["Date", "Tâche", "Par", "Note"], [[n["cree_le"], n["tache_nom"], n["par"], n["note"]] for n in donnees["nettoyages"]])
            + table("Lots / traçabilité", ["Reçu le", "Produit", "Fournisseur", "Lot", "Origine", "Qté", "DLC", "Ouvert le", "DLC ouverture", "Statut"],
                    [[l["recu_le"], l["produit"], l["fournisseur"], l["numero_lot"], l["origine"], l["quantite"], l["dlc"] or "", l["ouvert_le"] or "", l["dlc_ouverture"] or "", l["statut"]] for l in donnees["lots"]])
            + "</html>")


def creer_routeur(compte_actuel, exiger_resto, role_equipe) -> APIRouter:
    from fastapi import Depends as _D
    r = APIRouter(prefix="/restaurants/{restaurant_id}/hygiene", tags=["hygiene"],
                  dependencies=[_D(compte_actuel)])     # auth explicite sur TOUTES les routes (test de durcissement)

    def patron(request: Request, restaurant_id: str, compte_id: str = Depends(compte_actuel)) -> str:
        exiger_resto(compte_id, restaurant_id)
        if role_equipe(request):
            raise HTTPException(403, "Réservé au patron.")
        return restaurant_id

    def membre(request: Request, restaurant_id: str, compte_id: str = Depends(compte_actuel)) -> str:
        exiger_resto(compte_id, restaurant_id)
        return restaurant_id

    @r.get("/aujourdhui")
    def vue(rid: str = Depends(membre)):
        v = hygiene.aujourdhui(rid)
        v["alertes"] = hygiene.alertes_du_jour(rid)
        return v

    # -- réglages (patron)
    @r.get("/appareils")
    def appareils(rid: str = Depends(patron)):
        return {"appareils": hygiene.lister_appareils(rid)}

    @r.post("/appareils", status_code=201)
    def appareil_creer(corps: AppareilIn, rid: str = Depends(patron)):
        a = hygiene.creer_appareil(rid, corps.model_dump(exclude_none=True))
        if not a:
            raise HTTPException(400, "Appareil invalide (nom requis, température min ≤ max).")
        return a

    @r.patch("/appareils/{aid}")
    def appareil_maj(aid: str, corps: AppareilMaj, rid: str = Depends(patron)):
        a = hygiene.maj_appareil(rid, aid, corps.model_dump(exclude_none=True))
        if not a:
            raise HTTPException(404, "Appareil introuvable ou réglage invalide.")
        return a

    @r.delete("/appareils/{aid}")
    def appareil_suppr(aid: str, rid: str = Depends(patron)):
        if not hygiene.desactiver_appareil(rid, aid):
            raise HTTPException(404, "Appareil introuvable.")
        return {"ok": True}                      # désactivé : l'historique des relevés est conservé

    @r.get("/taches")
    def taches(rid: str = Depends(patron)):
        return {"taches": hygiene.lister_taches(rid)}

    @r.post("/taches", status_code=201)
    def tache_creer(corps: TacheIn, rid: str = Depends(patron)):
        t = hygiene.creer_tache(rid, corps.model_dump())
        if not t:
            raise HTTPException(400, "Tâche invalide (nom requis).")
        return t

    @r.delete("/taches/{tid}")
    def tache_suppr(tid: str, rid: str = Depends(patron)):
        if not hygiene.desactiver_tache(rid, tid):
            raise HTTPException(404, "Tâche introuvable.")
        return {"ok": True}

    # -- saisie (équipe)
    @r.post("/releves", status_code=201)
    def releve(corps: ReleveIn, rid: str = Depends(membre)):
        rel = hygiene.enregistrer_releve(rid, corps.appareil_id, corps.valeur, corps.par, corps.action_corrective)
        if not rel:
            raise HTTPException(404, "Appareil introuvable ou valeur invalide.")
        return rel

    @r.post("/nettoyages", status_code=201)
    def nettoyage(corps: NettoyageIn, rid: str = Depends(membre)):
        n = hygiene.cocher_nettoyage(rid, corps.tache_id, corps.par, corps.note)
        if not n:
            raise HTTPException(404, "Tâche introuvable.")
        return n

    @r.get("/lots")
    def lots(statut: str = "", rid: str = Depends(membre)):
        return {"lots": hygiene.lister_lots(rid, statut)}

    @r.post("/lots", status_code=201)
    def lot_creer(corps: LotIn, rid: str = Depends(membre)):
        l = hygiene.creer_lot(rid, corps.model_dump(exclude={"par", "lu_par_ia"}), corps.par, corps.lu_par_ia)
        if not l:
            raise HTTPException(400, "Lot invalide (produit requis).")
        return l

    @r.post("/lots/lire-etiquette")
    async def lire_etiquette(corps: PhotoIn, rid: str = Depends(membre)):
        """Photo d'étiquette → PROPOSITION de champs (OCR vision + LLM). Ne crée rien : l'humain
        relit et valide avant d'enregistrer. Repli honnête si l'OCR ou le LLM est indisponible."""
        if not corps.contenu_base64:
            raise HTTPException(400, "Photo manquante.")
        try:
            base64.b64decode(corps.contenu_base64.split(",")[-1], validate=False)
        except ValueError:
            raise HTTPException(400, "Photo illisible.")
        ocr = await carte_ia.lire_ocr(contenu_base64=corps.contenu_base64, nom_fichier=corps.nom_fichier)
        texte = (ocr.get("texte") or "").strip()
        if ocr.get("place_holder") or not texte:
            return {"propose": None, "note": ocr.get("note") or "Aucun texte lu sur la photo : saisissez le lot à la main."}
        try:
            brut = await carte_ia._completer(_PROMPT_ETIQUETTE, texte[:4000])
        except Exception as e:                    # noqa: BLE001
            return {"propose": None, "texte_lu": texte[:1000], "note": f"Lecture IA indisponible ({str(e)[:100]}) : saisissez à la main."}
        d = _objet_json(brut)
        if not d:
            return {"propose": None, "texte_lu": texte[:1000], "note": "L'IA n'a rien d'exploitable : saisissez à la main."}
        p = hd.normaliser_lot({**d, "produit": d.get("produit") or "À préciser"})
        return {"propose": p, "texte_lu": texte[:1000], "note": "Proposition à vérifier avant d'enregistrer."}

    @r.post("/lots/{lid}/ouvrir")
    def lot_ouvrir(lid: str, corps: OuvertureIn, rid: str = Depends(membre)):
        l = hygiene.ouvrir_lot(rid, lid, corps.jours_apres_ouverture)
        if not l:
            raise HTTPException(404, "Lot introuvable ou déjà ouvert.")
        return l

    @r.post("/lots/{lid}/cloturer")
    def lot_clore(lid: str, corps: ClotureIn, rid: str = Depends(membre)):
        l = hygiene.clore_lot(rid, lid, corps.statut)
        if not l:
            raise HTTPException(404, "Lot introuvable, déjà clos, ou statut invalide (consomme|jete).")
        return l

    # -- dossier de contrôle (patron)
    @r.get("/export")
    def export(du: str = "", au: str = "", format: str = "csv", rid: str = Depends(patron)):
        d = hygiene.exporter(rid, du, au)
        if format == "html":
            return HTMLResponse(_html(d))
        if format == "json":
            return d
        return Response(_csv(d), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="dossier-hygiene.csv"'})

    return r
