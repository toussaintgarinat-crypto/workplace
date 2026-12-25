"""HTML de la page du client : rendu serveur, sans JavaScript, tout texte échappé."""
from __future__ import annotations

from decimal import Decimal
from html import escape

import carte

FRANCHISE = "TVA non applicable, article 293 B du CGI"
_ETATS = {"a_venir": "à venir", "livree": "livrée, à valider", "validee": "validée",
          "emission": "facture en préparation", "facturee": "à payer", "payee": "payée"}
_DECISIONS = {"accepte": "accepté", "refuse": "refusé"}
_CSS = """
body{font:16px/1.5 system-ui,sans-serif;max-width:42rem;margin:0 auto;padding:1rem;color:#1d1d1f;background:#fff}
h1{font-size:1.5rem}h2{font-size:1.1rem;margin-top:2rem}table{width:100%;border-collapse:collapse}
td,th{padding:.4rem .2rem;border-bottom:1px solid #ddd;text-align:left;vertical-align:top}
.n{text-align:right;white-space:nowrap}.etape{border:1px solid #ddd;border-radius:8px;padding:.8rem;margin:.8rem 0}
input,button{font:inherit;padding:.6rem;margin:.2rem 0;max-width:100%}button{cursor:pointer}
@media(prefers-color-scheme:dark){body{background:#161618;color:#eee}td,th,.etape{border-color:#444}a{color:#8ab4ff}}
"""


def e(x) -> str:
    return escape(str("" if x is None else x), quote=True)


def euros(centimes: int) -> str:
    return f"{Decimal(centimes) / 100:,.2f}".replace(",", " ").replace(".", ",") + " €"


def document(titre: str, corps: str) -> str:
    return (f'<!doctype html><html lang="fr"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{e(titre)}</title><style>{_CSS}</style></head><body>{corps}</body></html>")


INTROUVABLE = document("Lien indisponible", "<h1>Ce lien n'est plus disponible</h1>"
                       "<p>Demandez un nouveau lien à votre prestataire.</p>")


def _lignes(devis: dict) -> str:
    rangs = "".join(
        f"<tr><td>{e(l.get('description'))}</td><td class=n>{e(l.get('quantite', 1))}</td>"
        f"<td class=n>{euros(round(Decimal(str(l.get('prixUnitaire', 0))) * 100))}</td></tr>" for l in devis.get("lignes") or [])
    return f"<table><tr><th>Prestation</th><th class=n>Qté</th><th class=n>Prix HT</th></tr>{rangs}</table>"


def _liens(livrables: list[dict]) -> str:
    return "".join(f'<br><a href="{e(l["url"])}" rel="noopener noreferrer">{e(l.get("note") or l["url"])}</a>'
                   for l in livrables if l.get("type") == "lien")


def _actions(etape: dict, jeton: str, iban: str) -> str:
    rang, h = etape["rang"], ""
    if etape["etat"] == "livree":
        h += (f'<form method="post" action="/c/{e(jeton)}/etapes/{rang}/valider">'
              "<button>Valider ce livrable</button></form>")
    if etape["etat"] == "facturee" and iban:
        h += f"<p>Virement : IBAN <strong>{e(iban)}</strong>, référence <strong>{e(etape['facture_numero'])}</strong></p>"
    if etape["etat"] == "facturee" and carte.configuree():
        h += (f'<form method="post" action="/c/{e(jeton)}/etapes/{rang}/carte">'
              "<button>Payer par carte</button></form>")
    if etape["etat"] in ("facturee", "payee"):
        h += f'<p><a href="/c/{e(jeton)}/factures/{rang}.pdf">Facture {e(etape["facture_numero"])} (PDF)</a></p>'
    return h


def _etape(etape: dict, jeton: str, iban: str) -> str:
    condition = {"accord": "à l'accord", "validation": "après validation du livrable",
                 "date": f"le {etape['date_due']}"}[etape["condition"]]
    return (f"<div class=etape><strong>{etape['rang']}. {e(etape['libelle'])}</strong> — "
            f"{euros(etape['montant_cents'])}<br>{e(condition)} · {_ETATS[etape['etat']]}"
            f"{_liens(etape['livrables'])}{_actions(etape, jeton, iban)}</div>")


def _totaux(projet: dict) -> str:
    etapes = projet["etapes"]
    ht, tva = sum(x["ht_cents"] for x in etapes), sum(x["tva_cents"] for x in etapes)
    if not tva:
        return f"<p><strong>Total : {euros(ht)}</strong><br>{FRANCHISE}</p>"
    note = ""
    ttc_devis = round(Decimal(str(projet["devis"].get("montant_ttc") or 0)) * 100)
    if ttc_devis != ht + tva:
        note = (f"<br>Le devis indique {euros(ttc_devis)} TTC : l'écart vient de l'arrondi de la TVA "
                "sur chaque facture.")
    return f"<p>Total HT : {euros(ht)}<br>TVA : {euros(tva)}<br><strong>Total TTC : {euros(ht + tva)}</strong>{note}</p>"


def _decision(projet: dict, jeton: str) -> str:
    if projet["statut"] == "propose":
        return (f'<h2>Votre décision</h2><form method="post" action="/c/{e(jeton)}/decision">'
                '<p><label>Votre nom et prénom<br><input name="nom" required minlength="2" maxlength="100"></label></p>'
                '<p><button name="decision" value="accepte">Accepter le devis et l\'échéancier</button> '
                '<button name="decision" value="refuse">Refuser</button></p></form>')
    preuve = projet["preuve"]
    return f"<p><strong>Devis {_DECISIONS[projet['statut']]}</strong> par {e(preuve['nom'])} le {e(preuve['date'][:10])}.</p>"


def page_projet(projet: dict, jeton: str, emetteur: dict) -> str:
    devis = projet["devis"]
    corps = (f"<p>{e(emetteur.get('raison_sociale'))}</p><h1>{e(projet['titre'])}</h1>"
             f"<p>Devis {e(devis.get('numero'))} pour {e(devis.get('client'))}</p>"
             f"{_lignes(devis)}{_totaux(projet)}<h2>Paiement par étapes</h2>"
             + "".join(_etape(x, jeton, emetteur.get("iban")) for x in projet["etapes"]))
    if projet["livraison_finale"] and all(x["etat"] == "payee" for x in projet["etapes"]):
        corps += ("<h2>Livraison finale</h2><p>"
                  + _liens([{"type": "lien", "url": projet["livraison_finale"]}]) + "</p>")
    corps += _decision(projet, jeton)
    return document(projet["titre"], corps)
