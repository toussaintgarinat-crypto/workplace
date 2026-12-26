"""S292 — routes des soirées à thème, montées par main.py (`app.include_router`).

Droits : le PATRON prépare. Le SERVEUR lit et anime (liste blanche domaine._PERMISSIONS).
Les JOUEURS passent par le code de table ; la bonne réponse ne sort qu'après la révélation et
la référence du morceau jamais."""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

import auth
import domaine
import soiree_domaine as d
import soiree_ia
import soiree_stockage as ss
import stockage


class SoireeIn(BaseModel):
    titre: str = ""
    theme: str = ""
    mode: str = "table"
    blindtest: bool = False


class QuestionsIn(BaseModel):
    questions: list[dict] = []
    version: Optional[str] = None      # celle lue par la page : refus si ça a changé ailleurs


class ProposerIn(BaseModel):
    nombre: int = 10


class NumeroIn(BaseModel):
    question_no: int


class RejoindreIn(BaseModel):
    nom: str = ""


class ReponseIn(BaseModel):
    question_no: int
    choix: int


def creer_soiree(rid: str, corps: SoireeIn) -> dict:
    titre = corps.titre.strip()[:80]
    if not titre or corps.mode not in d.MODES:
        raise HTTPException(422, "Titre obligatoire ; mode « table » ou « individuel ».")
    return ss.creer(rid, titre, corps.theme.strip()[:200] or titre, corps.mode, corps.blindtest)


def lire_soiree(rid: str, sid: str) -> dict:
    s = ss.lire(rid, sid)
    if not s:
        raise HTTPException(404, "Soirée introuvable.")
    return s


def _version(questions: list[dict]) -> str:
    champs = [[q["texte"], q["choix"], q["bonne"], q["reference"]] for q in questions]
    return hashlib.sha256(json.dumps(champs).encode()).hexdigest()[:16]


def detail(rid: str, sid: str) -> dict:
    """Vue de l'ANIMATEUR : réponses et références comprises."""
    s = lire_soiree(rid, sid)
    s["nb_reponses"] = ss.nb_reponses(sid, s["question_no"])
    s["classement"] = ss.classement(sid)
    s["version"] = _version(s["questions"])
    return s


def enregistrer_questions(rid: str, sid: str, brutes: list, version: Optional[str] = None) -> dict:
    s = lire_soiree(rid, sid)
    if version is not None and version != _version(s["questions"]):
        raise HTTPException(409, "Les questions ont changé ailleurs (assistant ou autre écran) : "
                                 "revenez à la liste et rouvrez la soirée.")
    propres = [d.question_propre(q, s["blindtest"]) for q in brutes]
    if len(brutes) > 50 or not all(propres):
        numero = next((n for n, q in enumerate(propres, 1) if not q), 51)
        raise HTTPException(422, f"Question {numero} incomplète : 4 choix différents, une bonne réponse"
                                 + (", et le morceau à lancer." if s["blindtest"] else "."))
    if not ss.remplacer_questions(rid, sid, propres):
        raise HTTPException(409, "Cette soirée a déjà été lancée.")
    return detail(rid, sid)


def _lancer(rid: str, sid: str) -> None:
    lire_soiree(rid, sid)
    refus = {"statut": "Cette soirée a déjà été lancée.", "vide": "Ajoutez d'abord des questions.",
             "occupe": "Une autre soirée est en cours."}
    res = ss.lancer(rid, sid)
    if res != "ok":
        raise HTTPException(409, refus[res])


async def animer(rid: str, sid: str, action: str, question_no: Optional[int], diffuser) -> dict:
    """lancer | suivante | reveler | terminer — commun aux écrans et à l'assistant."""
    if action == "lancer":
        _lancer(rid, sid)
    else:
        s = lire_soiree(rid, sid)
        no = s["question_no"] if question_no is None else question_no
        fait = (ss.suivante(rid, sid, no) if action == "suivante"
                else ss.reveler(rid, sid, no) if action == "reveler"
                else ss.terminer(rid, sid))
        if not fait:
            raise HTTPException(409, "La soirée a déjà avancé : actualisez l'écran.")
    await diffuser(rid)
    return detail(rid, sid)


def _signature(sid: str, pid: str) -> str:
    return auth._signer(f"j.{sid}.{pid}".encode())


def _joueur(sid: str, jeton: Optional[str]) -> dict | None:
    morceaux = (jeton or "").split(".")
    if len(morceaux) != 3 or morceaux[0] != "j" or not hmac.compare_digest(
            morceaux[2].encode(), _signature(sid, morceaux[1]).encode()):
        return None
    return ss.participant(sid, pid=morceaux[1])


def _nom_tablee(table: dict, actuel: str = "") -> str:
    """Dernier surnom non vide de la tablée, sinon « Table N »."""
    return stockage.nom_session_courant(table["id"]) or actuel or f"Table {table['numero']}"


def creer_routeur(*, compte_actuel, exige_resto, table_par_code, exige_adhesion, cle_convive,
                  limiter, diffuser, service_garde, resoudre_compte_resto) -> APIRouter:
    r = APIRouter()

    def mien(compte_id: str, restaurant_id: str) -> str:
        exige_resto(compte_id, restaurant_id)
        return restaurant_id

    base = "/restaurants/{restaurant_id}/soirees"

    @r.get(base)
    def lister(restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return {"soirees": ss.lister(rid)}

    @r.post(base, status_code=201)
    def creer(corps: SoireeIn, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return creer_soiree(rid, corps)

    @r.get(base + "/{sid}")
    def lire(sid: str, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return detail(rid, sid)

    @r.put(base + "/{sid}/questions")
    def questions(sid: str, corps: QuestionsIn, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return enregistrer_questions(rid, sid, corps.questions, corps.version)

    @r.post(base + "/{sid}/proposer")
    async def proposer(sid: str, corps: ProposerIn, restaurant_id: str,
                       compte_id: str = Depends(compte_actuel)):
        s = lire_soiree(mien(compte_id, restaurant_id), sid)
        return await soiree_ia.proposer(s["theme"], s["blindtest"], corps.nombre)

    @r.delete(base + "/{sid}")
    def supprimer(sid: str, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        if not ss.supprimer(rid, sid):
            raise HTTPException(404, "Soirée introuvable.")
        return {"supprime": True}

    @r.post(base + "/{sid}/lancer")
    async def lancer(sid: str, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return await animer(rid, sid, "lancer", None, diffuser)

    @r.post(base + "/{sid}/suivante")
    async def suivante(sid: str, corps: NumeroIn, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return await animer(rid, sid, "suivante", corps.question_no, diffuser)

    @r.post(base + "/{sid}/reveler")
    async def reveler(sid: str, corps: NumeroIn, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return await animer(rid, sid, "reveler", corps.question_no, diffuser)

    @r.post(base + "/{sid}/terminer")
    async def terminer(sid: str, restaurant_id: str, compte_id: str = Depends(compte_actuel)):
        rid = mien(compte_id, restaurant_id)
        return await animer(rid, sid, "terminer", None, diffuser)

    # ── Assistant (surface de service) ───────────────────────────
    service = "/service/restaurants/{restaurant_id}/soirees"

    def vise(restaurant_id: str, ctx=Depends(service_garde)) -> str:
        resoudre_compte_resto(ctx, restaurant_id)
        return restaurant_id

    # `service_garde` est déclaré sur CHAQUE route (filet test_durcissement).
    @r.get(service, dependencies=[Depends(service_garde)])
    def service_lister(rid: str = Depends(vise)):
        return {"soirees": ss.lister(rid)}

    @r.post(service, status_code=201, dependencies=[Depends(service_garde)])
    def service_creer(corps: SoireeIn, rid: str = Depends(vise)):
        return creer_soiree(rid, corps)

    @r.post(service + "/{sid}/proposer", dependencies=[Depends(service_garde)])
    async def service_proposer(sid: str, corps: ProposerIn, rid: str = Depends(vise)):
        """L'assistant AJOUTE au brouillon : le restaurateur relit avant de lancer."""
        s = lire_soiree(rid, sid)
        if s["statut"] != "brouillon":
            raise HTTPException(409, "Cette soirée a déjà été lancée.")
        prop = await soiree_ia.proposer(s["theme"], s["blindtest"], corps.nombre)
        if prop["questions"] and not ss.ajouter_questions(rid, sid, prop["questions"]):
            raise HTTPException(409, "Cette soirée a déjà été lancée.")
        s = lire_soiree(rid, sid)          # relu APRÈS l'IA : une correction faite entre-temps reste
        return {"nb_questions": len(s["questions"]), "questions": s["questions"], "note": prop["note"]}

    def _route_animer(action: str):
        async def f(sid: str, rid: str = Depends(vise)):
            return await animer(rid, sid, action, None, diffuser)
        r.add_api_route(service + "/{sid}/" + action, f, methods=["POST"], name=f"service_{action}",
                        dependencies=[Depends(service_garde)])

    for action in ("lancer", "suivante", "reveler", "terminer"):
        _route_animer(action)

    # ── Joueurs ──────────────────────────────────────────────────
    def _courante(rid: str) -> dict:
        s = ss.en_cours(rid)
        if not s:
            raise HTTPException(409, "Aucune soirée en cours.")
        return s

    @r.get("/t/{code}/soiree")
    def etat(code: str, x_joueur: Optional[str] = Header(None)):
        t = table_par_code(code)
        rid = t["restaurant_id"]
        s = ss.en_cours(rid) or ss.derniere_terminee(rid)
        if not s:
            return {"soiree": None}
        s = ss.lire(rid, s["id"])
        no, finie = s["question_no"], s["statut"] == "terminee"
        revelee = s["phase"] == "revelee"
        q = s["questions"][no - 1] if no and not finie else None
        p = (ss.participant(s["id"], cle=t["id"]) if s["mode"] == "table"
             else _joueur(s["id"], x_joueur))
        scores = ss.classement(s["id"])          # seules les questions révélées sont notées
        classement = scores if (revelee or finie) else []
        vue = {"id": s["id"], "titre": s["titre"], "mode": s["mode"], "statut": s["statut"],
               "phase": s["phase"], "question_no": no, "total": len(s["questions"]),
               "question": {"texte": q["texte"], "choix": q["choix"]} if q else None,
               "moi": {"rejoint": bool(p), "nom": p["nom"] if p else (
                           _nom_tablee(t) if s["mode"] == "table" else ""),
                       "choix": ss.reponse(p["id"], no) if p else None,
                       "score": next((x["score"] for x in scores if p and x["id"] == p["id"]), None)},
               "classement": [{"nom": x["nom"], "table_numero": x["table_numero"], "score": x["score"],
                               "rang": x["rang"], "moi": bool(p and x["id"] == p["id"])}
                              for x in classement]}
        if q and revelee:
            vue["bonne"] = q["bonne"]
        return {"soiree": vue}

    @r.post("/t/{code}/soiree/rejoindre")
    def rejoindre(code: str, corps: RejoindreIn, request: Request,
                  x_joueur: Optional[str] = Header(None), x_table_session: Optional[str] = Header(None),
                  x_badge_convive: Optional[str] = Header(None)):
        t = table_par_code(code)
        s = _courante(t["restaurant_id"])
        if s["mode"] != "individuel":
            raise HTTPException(409, "Cette soirée se joue en équipe de table.")
        p = _joueur(s["id"], x_joueur)
        if not p:
            limiter(request, "soiree", 200)          # toute la salle partage l'IP du Wi-Fi
            exige_adhesion(t, x_table_session)
            nom = domaine.Convive.normaliser(corps.nom)[:40].strip()
            session, reserves = stockage.convives_badges(t["id"])
            if nom.lower() in reserves and x_badge_convive != cle_convive(t["id"], session, nom):
                raise HTTPException(409, f"« {nom} » est déjà pris par un badge à cette table : "
                                         "choisissez un autre prénom.")
            p = ss.inscrire(s["id"], stockage._id(), nom, t, unique=True)
        return {"joueur": f"j.{p['id']}.{_signature(s['id'], p['id'])}", "nom": p["nom"]}

    @r.post("/t/{code}/soiree/repondre")
    def repondre(code: str, corps: ReponseIn, x_joueur: Optional[str] = Header(None),
                 x_table_session: Optional[str] = Header(None)):
        t = table_par_code(code)
        s = _courante(t["restaurant_id"])
        if not 0 <= corps.choix < d.NB_CHOIX:
            raise HTTPException(422, "Choix inconnu.")
        if s["mode"] == "table":
            exige_adhesion(t, x_table_session)
            p = ss.inscrire(s["id"], t["id"], _nom_tablee(t), t, unique=False)
            ss.renommer(p["id"], _nom_tablee(t, p["nom"]))
        else:
            p = _joueur(s["id"], x_joueur)
            if not p:
                raise HTTPException(401, "Rejoignez la soirée pour répondre.")
        if not ss.repondre(s["id"], p["id"], corps.question_no, corps.choix):
            raise HTTPException(409, "Les réponses sont fermées pour cette question.")
        return {"choix": corps.choix}

    return r
