"""HTML de la page du client : rendu serveur, sans JavaScript, tout texte échappé."""
from __future__ import annotations

from decimal import Decimal
from html import escape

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
        f"<td class=n>{e(l.get('prixUnitaire', 0))} €</td></tr>" for l in devis.get("lignes") or [])
    return f"<table><tr><th>Prestation</th><th class=n>Qté</th><th class=n>Prix HT</th></tr>{rangs}</table>"


def _etape(etape: dict) -> str:
    condition = {"accord": "à l'accord", "validation": "après validation du livrable",
                 "date": f"le {etape['date_due']}"}[etape["condition"]]
    return (f"<div class=etape><strong>{etape['rang']}. {e(etape['libelle'])}</strong> — "
            f"{euros(etape['montant_cents'])}<br>{e(condition)} · {_ETATS[etape['etat']]}</div>")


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
             + "".join(_etape(x) for x in projet["etapes"]) + _decision(projet, jeton))
    return document(projet["titre"], corps)
