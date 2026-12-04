"""Domaine PUR de l'approvisionnement (S271) — aucune I/O.

Produits (kg, L, caisses…), seuils, consommation récente et suggestion de commande par
fournisseur. La consommation vient des COMMANDES (recette × quantité) ; elle ne sert JAMAIS à
décider qu'un plat est disponible (c'est la cuisine qui fixe ses portions du jour)."""
from __future__ import annotations

import csv
import io
import math

UNITES = ("kg", "g", "L", "cl", "piece", "caisse", "carton", "bouteille", "sachet", "botte")
JOURS_COUVERTURE_DEFAUT = 7
FENETRE_CONSO_JOURS = 7


def normaliser_unite(brut) -> str:
    v = str(brut or "").strip().lower().replace("é", "e").replace("è", "e")
    v = {"l": "L", "litre": "L", "litres": "L", "pièce": "piece", "pieces": "piece",
         "caisses": "caisse", "cartons": "carton", "bouteilles": "bouteille"}.get(v, v)
    return v if v in UNITES else (str(brut or "").strip()[:12] or "piece")


def nombre(brut, defaut: float = 0.0, mini: float = 0.0, maxi: float = 1e9) -> float:
    try:
        return max(mini, min(maxi, round(float(brut), 3)))
    except (TypeError, ValueError):
        return defaut


def arrondi_lot(quantite: float, lot: float) -> float:
    """Arrondi au multiple de lot SUPÉRIEUR (on ne commande pas une demi-caisse)."""
    if quantite <= 0:
        return 0.0
    if lot and lot > 0:
        return round(math.ceil(round(quantite / lot, 6)) * lot, 3)
    return round(quantite, 3)


def suggerer(produit: dict, conso_jour: float, jours_couverture: int, delai_jours: int) -> dict | None:
    """Quantité à commander pour UN produit, ou None si rien à faire.

    Déclencheur : stock ≤ seuil, OU stock qui ne tient pas jusqu'à la livraison
    (stock < consommation/jour × délai). Cible = seuil + consommation/jour × jours de couverture.
    Quantité = cible − stock, arrondie au lot supérieur."""
    stock, seuil = produit["stock"], produit["seuil"]
    sous_seuil = stock <= seuil and (seuil > 0 or conso_jour > 0)
    rupture_avant_livraison = conso_jour > 0 and stock < conso_jour * max(0, delai_jours)
    if not (sous_seuil or rupture_avant_livraison):
        return None
    cible = seuil + conso_jour * max(1, jours_couverture)
    qte = arrondi_lot(cible - stock, produit.get("lot") or 0)
    if qte <= 0:
        return None
    raison = "sous le seuil" if sous_seuil else "ne tiendra pas jusqu'à la livraison"
    return {"produit_id": produit["id"], "nom": produit["nom"], "unite": produit["unite"],
            "stock": stock, "seuil": seuil, "conso_jour": round(conso_jour, 3),
            "quantite": qte, "raison": raison}


def _q(x: float) -> str:
    return (f"{x:g}")


def texte_bon(restaurant: str, fournisseur: dict, lignes: list[dict], numero: int, note: str = "") -> str:
    """Bon de commande en texte brut, prêt à coller dans un mail / SMS / WhatsApp."""
    out = [f"Bon de commande n°{numero} — {restaurant}", f"Fournisseur : {fournisseur['nom']}", ""]
    out += [f"- {l['nom']} : {_q(l['quantite'])} {l['unite']}" for l in lignes]
    if note:
        out += ["", f"Note : {note}"]
    out += ["", "Merci de confirmer la disponibilité et la date de livraison."]
    return "\n".join(out)


def csv_bon(lignes: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["produit", "quantite", "unite"])
    for l in lignes:
        # Neutralise l'injection de formule tableur (=, +, -, @) dans un nom de produit.
        nom = l["nom"]
        w.writerow([("'" + nom) if nom[:1] in "=+-@" else nom, _q(l["quantite"]), l["unite"]])
    return buf.getvalue()
