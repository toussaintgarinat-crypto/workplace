"""Canal d'envoi des approbations vers la brique `connexion` (Telegram) — S245.

Best-effort : une brique injoignable ne doit JAMAIS faire échouer ni l'exécution d'un outil
ni une décision déjà enregistrée. Le code à 6 chiffres d'un destructif n'est JAMAIS envoyé ici :
il ne vit que dans l'app (GET /approbations/en_attente)."""
import logging
import os

import httpx

import approbations
import approbations_mail
import verification_client
import orchestrateur

logger = logging.getLogger(__name__)

_ICONES = {"approuvee": "✅ Approuvée", "refusee": "❌ Refusée", "expiree": "⌛ Expirée",
           "executee": "✅ Exécutée", "echec": "⚠️ Échec"}


def charge_notification(demande: dict, relance: bool = False, code_par_mail: bool = False) -> dict:
    prerequis = demande.get("prerequis") or {}
    return {"id": demande["id"], "resume": demande["resume"],
            "sensibilite": demande["sensibilite"],
            "utilisateur": demande["utilisateur"],
            "prerequis_ok": all(prerequis.values()) if prerequis else True,
            "relance": relance, "expire_a": demande["expire_a"],
            "code_par_mail": bool(code_par_mail)}   # le code lui-même n'est JAMAIS dans la charge


def texte_final(demande: dict) -> str:
    etat = _ICONES.get(demande["statut"], demande["statut"])
    par = f" par {demande['decide_par']}" if demande.get("decide_par") else ""
    return f"{etat}{par}\n{demande['resume']}"


async def _poster(registre, chemin: str, corps: dict) -> dict:
    base = orchestrateur._brique_base(registre, "connexion")
    entetes = {}
    cle = os.getenv("CONNEXION_KEY", "")
    if cle:
        entetes["X-API-Key"] = cle
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(f"{base}{chemin}", json=corps, headers=entetes)
        r.raise_for_status()
        return r.json()


def _messages_valides(brut) -> list[dict]:
    """Ne garde que les {chat_id, message_id} bien formés, sans doublon, ordre conservé."""
    if not isinstance(brut, list):
        return []
    vus, sortie = set(), []
    for m in brut:
        if not isinstance(m, dict) or m.get("chat_id") is None or m.get("message_id") is None:
            continue
        cle = (str(m["chat_id"]), str(m["message_id"]))
        if cle not in vus:
            vus.add(cle)
            retenu = {"chat_id": m["chat_id"], "message_id": m["message_id"]}
            if m.get("bot"):  # S289 : le bot qui l'a envoyé est le seul à pouvoir l'éditer
                retenu["bot"] = str(m["bot"])
            sortie.append(retenu)
    return sortie


def _entreprise_de(demande: dict) -> str | None:
    """S289 — l'entreprise dans laquelle la demande a été faite, pour l'envoyer sur son bot."""
    try:
        return ((approbations.args_de(demande["id"]) or {}).get("_entreprise") or {}).get("id")
    except Exception:  # noqa: BLE001 — à défaut, bot principal
        return None


async def notifier(registre, demande: dict, relance: bool = False) -> None:
    try:
        # S261 : le code d'un destructif part par E-MAIL (autre canal = double vérification).
        code_par_mail = False
        if demande.get("sensibilite") == "destructif" and demande.get("id"):
            ligne = approbations.lire(demande["id"]) or {}
            if ligne.get("statut") == "en_attente":
                if verification_client.actif():   # S262 : la brique génère, envoie, vérifie
                    vid = ligne.get("verif_id")
                    if not vid:   # relance : le code déjà envoyé reste valable
                        vid = await verification_client.demander(ligne)
                        if vid:
                            approbations.enregistrer_verif(demande["id"], vid)
                    code_par_mail = bool(vid)
                else:
                    code_par_mail = await approbations_mail.envoyer_code(ligne, ligne.get("code"))
        charge = charge_notification(demande, relance, code_par_mail)
        entreprise = _entreprise_de(demande)
        if entreprise:
            charge["entreprise"] = entreprise
        rep = await _poster(registre, "/approbation/notifier", charge)
        messages = _messages_valides(rep.get("messages") if isinstance(rep, dict) else None)
        if messages and demande.get("id"):
            if relance:   # on garde les messages d'avant : ils restent éditables
                existants = _messages_valides((approbations.lire(demande["id"]) or {})
                                              .get("messages"))
                messages = _messages_valides(existants + messages)
            approbations.enregistrer_messages(demande["id"], messages)
    except Exception as ex:  # noqa: BLE001 — jamais bloquant
        logger.warning("Approbation %s : notification Telegram impossible : %s",
                       demande.get("id", "?")[:8], ex)


async def mettre_a_jour(registre, demande: dict) -> None:
    """Édite les messages Telegram vers l'état final (✅ / ❌ / ⌛)."""
    if not demande.get("messages") or demande.get("statut") == "en_attente":
        return
    try:
        await _poster(registre, "/approbation/mettre_a_jour",
                      {"messages": demande["messages"], "texte": texte_final(demande)})
    except Exception as ex:  # noqa: BLE001
        logger.warning("Approbation %s : mise à jour Telegram impossible : %s",
                       demande.get("id", "?")[:8], ex)
