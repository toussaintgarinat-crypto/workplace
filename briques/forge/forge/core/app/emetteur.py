"""Identité d'émetteur d'une structure (S266) — pour gérer PLUSIEURS petites structures.

Une facture est émise PAR une entité juridique : raison sociale, SIRET, adresse… figurent sur
le document et dans l'e-mail d'envoi. Ces mentions vivent dans `Ventures.profil_entreprise
["emetteur"]` (JSONB, aucune migration) ; une facture est rattachée à sa structure via
`FacturesDocs.pole_id → Poles.venture_id → Ventures`.

Ce module ne touche que la LECTURE de cette identité et la numérotation :
  • `emetteur_de_pole` : identité résolue d'un pôle (ou None si le document n'est rattaché à
    aucune structure → comportement historique inchangé) ;
  • `manquants` : mentions obligatoires absentes (bloque l'envoi d'une facture de structure) ;
  • `prefixe_numerotation` + `prochain_numero` : une suite de numéros PAR structure.
"""
from __future__ import annotations

import html
import re
import uuid as uuidlib

from sqlalchemy import select

from app.db import SessionLocal
from app.models import FacturesDocs, Poles, Ventures

# Mentions sans lesquelles on n'émet pas une facture au nom d'une structure.
OBLIGATOIRES = ("raison_sociale", "siret", "adresse")
_PREFIXE = re.compile(r"^[A-Z0-9]{1,6}$")


def _uuid(v):
    try:
        return uuidlib.UUID(str(v))
    except (ValueError, TypeError):
        return None


async def emetteur_de_pole(pole_id) -> dict | None:
    """Identité d'émetteur de la structure d'un pôle, ou None si le pôle n'a pas de structure."""
    pu = _uuid(pole_id)
    if pu is None:
        return None
    async with SessionLocal() as s:
        pole = (await s.execute(select(Poles).where(Poles.id == pu))).scalar_one_or_none()
        vu = _uuid(pole.venture_id) if pole is not None else None
        v = (await s.execute(select(Ventures).where(Ventures.id == vu))).scalar_one_or_none() if vu else None
    if v is None:
        return None
    em = dict((v.profil_entreprise or {}).get("emetteur") or {})
    em.setdefault("raison_sociale", v.nom)
    em["venture_id"] = str(v.id)
    em["venture_nom"] = v.nom
    return em


async def emetteur_de_document(doc) -> dict | None:
    """Identité portée par un document : figée à sa validation, sinon celle de la structure. La
    mention TVA figée remplace le texte libre de la fiche."""
    courante = await emetteur_de_pole(doc.pole_id) if doc.pole_id else None
    if doc.emetteur_fige:
        em = _completer(doc.emetteur_fige, courante)
    else:
        em = courante
    if em and doc.regime_tva:
        return {**em, "mention_tva": doc.mention_tva or ""}
    if em and not doc.emetteur_fige:
        return await _mention_courante(doc, em)
    return em


def _completer(figee: dict, courante: dict | None) -> dict:
    """Une mention obligatoire absente à l'émission se complète depuis la fiche, tant que celle-ci
    désigne la même entreprise. Ce qui était renseigné n'est jamais remplacé."""
    a, b = (re.sub(r"\D", "", str((e or {}).get("siret") or ""))[:9] for e in (figee, courante))
    if not courante or (a and b and a != b):
        return figee
    ajouts = {k: courante[k] for k in (*OBLIGATOIRES, "code_postal", "ville")
              if not str(figee.get(k) or "").strip() and courante.get(k)}
    return {**figee, **ajouts}


async def _mention_courante(doc, em: dict) -> dict:
    """Devis et brouillons, module actif : la mention suit le statut du moment."""
    from app import delegation
    from app.tva import service, validation

    reg = await service.reglage(service.siren_de(em), delegation.groupe(doc.user_id))
    if reg is None:
        return em
    return {**em, "mention_tva": "" if reg.statut == "assujetti" else validation.MENTION}


def manquants(em: dict | None) -> list[str]:
    """Mentions obligatoires absentes (la raison sociale retombe sur le nom de la venture)."""
    if not em:
        return []
    return [k for k in OBLIGATOIRES if not str(em.get(k) or "").strip()]


def prefixe_numerotation(em: dict | None) -> str | None:
    """Préfixe de la suite de numéros d'une structure : `prefixe_facture` explicite, sinon les
    initiales du nom (A-Z0-9, 6 max). None = pas de structure → numérotation historique."""
    if not em:
        return None
    explicite = re.sub(r"[^A-Za-z0-9]", "", str(em.get("prefixe_facture") or "")).upper()
    if _PREFIXE.match(explicite):
        return explicite
    mots = re.findall(r"[A-Za-z0-9]+", str(em.get("venture_nom") or em.get("raison_sociale") or ""))
    initiales = "".join(m[0] for m in mots).upper()[:6]
    return initiales if _PREFIXE.match(initiales) else "X"


async def prochain_numero(s, type_: str, user_id: str, prefixe: str | None) -> str:
    """Numéro suivant dans la suite (type, structure) : MAX existant + 1, jamais « nombre de
    documents + 1 » (supprimer un brouillon au milieu faisait réémettre un numéro déjà donné).

    Sans préfixe : `FACT-AAAA-NNNN` / `DEVIS-AAAA-NNNN` (historique, suite continue d'une année
    sur l'autre). Avec préfixe : `FACT-ABC-AAAA-NNNN` — suite propre à la structure."""
    import datetime
    base = "DEVIS" if type_ == "devis" else "FACT"
    motif = re.compile(rf"^{base}-{re.escape(prefixe)}-\d{{4}}-(\d+)$" if prefixe
                       else rf"^{base}-\d{{4}}-(\d+)$")
    numeros = (await s.execute(
        select(FacturesDocs.numero).where(FacturesDocs.user_id == user_id, FacturesDocs.type == type_)
    )).scalars().all()
    n = max((int(m.group(1)) for x in numeros if (m := motif.match(x or ""))), default=0) + 1
    annee = datetime.datetime.utcnow().year
    return f"{base}-{prefixe}-{annee}-{n:04d}" if prefixe else f"{base}-{annee}-{n:04d}"


def bloc_html(em: dict | None) -> str:
    """Pied d'e-mail : identité légale de l'émetteur (vide si pas de structure)."""
    if not em:
        return ""
    e = lambda k: html.escape(str(em.get(k) or "").strip())  # noqa: E731
    lignes = [f"<strong>{e('raison_sociale')}</strong>"
              + (f" — {e('forme_juridique')}" if e("forme_juridique") else "")
              + (f" au capital de {e('capital')}" if e("capital") else "")]
    adr = " ".join(x for x in (e("adresse"), e("code_postal"), e("ville")) if x)
    if adr:
        lignes.append(adr)
    ids = " · ".join(x for x in (
        f"SIRET {e('siret')}" if e("siret") else "",
        e("rcs"),
        f"TVA {e('tva_intracom')}" if e("tva_intracom") else "") if x)
    if ids:
        lignes.append(ids)
    if e("mention_tva"):
        lignes.append(e("mention_tva"))
    contact = " · ".join(x for x in (e("email"), e("telephone")) if x)
    if contact:
        lignes.append(contact)
    if e("iban"):
        lignes.append(f"IBAN {e('iban')}" + (f" · BIC {e('bic')}" if e("bic") else ""))
    return ('<p style="color:#666;font-size:12px;line-height:1.5">' + "<br>".join(lignes) + "</p>")
