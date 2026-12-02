"""Génération du PDF de courrier normalisé (A4, adresse destinataire en fenêtre d'enveloppe
DL à droite, expéditeur à gauche). WeasyPrint importé PARESSEUSEMENT (libs natives) : les tests
mockent `_rendu`."""
from __future__ import annotations

import html as _h

_CSS = """
@page { size: A4; margin: 20mm 20mm 20mm 25mm; @bottom-center { content: counter(page) " / " counter(pages); font-size: 8pt; } }
body { font-family: Helvetica, Arial, sans-serif; font-size: 11pt; line-height: 1.4; }
.exp { position: absolute; top: 0; left: 0; width: 80mm; font-size: 9pt; }
.dest { position: absolute; top: 40mm; left: 100mm; width: 85mm; height: 30mm; font-size: 11pt; }
.corps { margin-top: 85mm; }
.objet { font-weight: bold; margin: 8mm 0 6mm; }
.ref { font-size: 9pt; color: #444; }
"""


def _bloc(adr: dict) -> str:
    lignes = [adr.get("nom"), adr.get("ligne1"), adr.get("ligne2"),
              f"{adr.get('code_postal', '')} {adr.get('ville', '')}".strip()]
    return "<br>".join(_h.escape(x) for x in lignes if x)


def construire_html(c: dict) -> str:
    corps = "".join(f"<p>{_h.escape(p)}</p>" for p in c["corps"].split("\n\n") if p.strip())
    ref = f"<div class='ref'>Réf. : {_h.escape(c['reference_dossier'])}</div>" if c.get("reference_dossier") else ""
    return (f"<html><head><meta charset='utf-8'><style>{_CSS}</style></head><body>"
            f"<div class='exp'>{_bloc(c['expediteur'])}</div>"
            f"<div class='dest'>{_bloc(c['destinataire'])}</div>"
            f"<div class='corps'>{ref}<div class='objet'>Objet : {_h.escape(c['objet'])}</div>{corps}</div>"
            f"</body></html>")


def _rendu(html: str) -> tuple[bytes, int]:
    from weasyprint import HTML  # import paresseux
    doc = HTML(string=html).render()
    return doc.write_pdf(), len(doc.pages)


def generer(courrier: dict) -> tuple[bytes, int]:
    """-> (pdf, nb_pages)"""
    return _rendu(construire_html(courrier))
