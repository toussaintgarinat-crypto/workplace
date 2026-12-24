"""PDF d'une facture ou d'un devis : mentions obligatoires, rendu par la brique `export`.

`contenu_html` produit UN bloc HTML sans ligne vide : `export` attend du Markdown, qui laisse
un tel bloc intact. Toute saisie est échappée (WeasyPrint chargerait une ressource distante).
"""
from __future__ import annotations

import datetime
import html
import json
import os

import httpx

from app.tva import argent

_CASE = "padding:5px 8px;border-bottom:1px solid #ddd"
_LIBELLES = {"raison_sociale": "raison sociale", "siret": "SIRET", "adresse": "adresse"}


def _e(v) -> str:
    return html.escape(str(v or "").strip()).replace("\r", "").replace("\n", "<br>")


def _eur(x) -> str:
    return f"{(x or 0):,.2f}".replace(",", " ").replace(".", ",") + " €"


def _nombre(x) -> str:
    return f"{float(x):g}".replace(".", ",")


def manquants(doc, em: dict | None) -> list[str]:
    """Ce qui empêche d'émettre le document. Liste vide = PDF possible."""
    if not em:
        return ["structure émettrice"]
    out = [lib for k, lib in _LIBELLES.items() if not str(em.get(k) or "").strip()]
    if doc.type == "facture":
        if (doc.total_tva or 0) > 0 and not str(em.get("tva_intracom") or "").strip():
            out.append("numéro de TVA intracommunautaire")
        if not (doc.client_adresse or "").strip():
            out.append("adresse du client")
    return out


def _emission(doc) -> datetime.date:
    try:
        return datetime.date.fromisoformat((doc.date_emission or "")[:10])
    except ValueError:
        return (doc.created_at or datetime.datetime.utcnow()).date()


def contenu_html(doc, em: dict) -> str:
    facture = doc.type == "facture"
    emission = _emission(doc)
    lignes = json.loads(doc.lignes or "[]")
    taux_doc = doc.tva_taux or 0
    par_taux = argent.bases_par_taux(lignes, taux_doc)
    rangs = []
    for l in lignes:
        q, pu, taux = argent.dec(l.get("quantite", 1)), argent.dec(l.get("prixUnitaire", 0)), argent.dec(l.get("tva", taux_doc))
        chiffres = (_nombre(q), _eur(pu), f"{_nombre(taux)} %", _eur(q * pu))
        rangs.append(f"<tr><td style='{_CASE}'>{_e(l.get('description'))}</td>"
                     + "".join(f"<td style='{_CASE};text-align:right;white-space:nowrap'>{c}</td>" for c in chiffres)
                     + "</tr>")

    vendeur = [f"<strong>{_e(em.get('raison_sociale'))}</strong>", _e(em.get("forme_juridique")),
               _e(em.get("adresse")), _e(f"{em.get('code_postal', '')} {em.get('ville', '')}"),
               f"SIRET {_e(em.get('siret'))}", _e(em.get("rcs")),
               f"TVA {_e(em['tva_intracom'])}" if em.get("tva_intracom") else "",
               _e(em.get("email")), _e(em.get("telephone"))]
    totaux = [f"Total HT : {_eur(doc.total_ht)}"]
    totaux += [f"TVA {_nombre(t)} % : {_eur(argent.au_centime(base * t / 100))}" for t, base in sorted(par_taux.items(), reverse=True)]
    totaux.append(f"<strong>Total TTC : {_eur(doc.total_ttc)}</strong>")

    blocs = [f"<h1>{'Facture' if facture else 'Devis'} {_e(doc.numero)}</h1>",
             f"<p>Date d'émission : {emission:%d/%m/%Y}</p>",
             "<p>" + "<br>".join(x for x in vendeur if x) + "</p>",
             f"<p>Client :<br><strong>{_e(doc.client_nom)}</strong><br>{_e(doc.client_adresse)}</p>",
             "<table style='width:100%;border-collapse:collapse'><tr>"
             f"<th style='{_CASE};text-align:left'>Description</th>"
             + "".join(f"<th style='{_CASE};text-align:right'>{t}</th>" for t in ("Qté", "P.U. HT", "TVA", "Total HT"))
             + "</tr>" + "".join(rangs) + "</table>",
             "<p align='right'>" + "<br>".join(totaux) + "</p>"]
    if em.get("mention_tva"):
        blocs.append(f"<p>{_e(em['mention_tva'])}</p>")
    if doc.notes:
        blocs.append(f"<p>{_e(doc.notes)}</p>")
    if facture:
        try:
            echeance = datetime.date.fromisoformat((doc.date_echeance or "")[:10])
        except ValueError:
            echeance = emission + datetime.timedelta(days=30)
        iban = f"<br>IBAN {_e(em['iban'])}" + (f" · BIC {_e(em['bic'])}" if em.get("bic") else "") \
            if em.get("iban") else ""
        blocs.append(f"<p>Échéance de paiement : {echeance:%d/%m/%Y}{iban}<br>"
                     "Pénalités de retard : trois fois le taux d'intérêt légal. Indemnité forfaitaire pour "
                     "frais de recouvrement : 40 € (clients professionnels). Pas d'escompte pour paiement "
                     "anticipé.</p>")
    else:
        blocs.append(f"<p>{_e(doc.conditions)}</p><p>Bon pour accord (date et signature) :</p><p><br><br></p>")
    return "<div>" + "".join(blocs) + "</div>"


async def rendre(titre: str, contenu: str) -> bytes:
    """Appelle la brique `export` (POST /pdf puis téléchargement)."""
    base = os.getenv("EXPORT_URL", "http://host.docker.internal:6150").rstrip("/")
    entetes = {"X-API-Key": os.environ["EXPORT_KEY"]} if os.getenv("EXPORT_KEY") else {}
    async with httpx.AsyncClient(timeout=60, headers=entetes) as c:
        r = await c.post(f"{base}/pdf", json={"titre": titre, "markdown": contenu, "theme": "rapport"})
        r.raise_for_status()
        f = await c.get(f"{base}{r.json()['url']}")
        f.raise_for_status()
        return f.content
