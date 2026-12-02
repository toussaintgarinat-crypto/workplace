"""Tests de la couche d'intentions (S259) — pur, hors-ligne.
    $ cd core && python3 test_intentions.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import intentions  # noqa: E402

TAX = {"domaines": [{
    "id": "d1", "label": "Domaine 1", "icone": "x",
    "sous_domaines": [{"id": "s1", "label": "Sous 1", "cartes": [
        {"id": "c-pleine", "label": "Pleine", "description": "a"},
        {"id": "c-vide", "label": "Vide", "description": "b", "pistes": [{"nom": "Outil X"}]},
    ]}]}]}


def _cap(nom, brique, carte=None):
    return {"nom": nom, "brique": brique, "carte": carte}


def test_taxonomie_reelle_est_valide():
    tax = intentions.charger_taxonomie()
    assert intentions.valider(tax) == []
    assert len(intentions.cartes_index(tax)) >= 20


def test_valider_detecte_doublons_et_champs_manquants():
    mauvais = {"domaines": [{"id": "d", "label": "D", "sous_domaines": [{"id": "s", "label": "S", "cartes": [
        {"id": "x", "label": "X", "description": "a"}, {"id": "x", "label": "X2"}]}]}]}
    err = intentions.valider(mauvais)
    assert any("en double : x" in e for e in err)
    assert any("sans description" in e for e in err)


def test_arbre_rattache_les_capacites_et_marque_les_manques():
    v = intentions.arbre(TAX, [_cap("a", "b1", "c-pleine"), _cap("z", "b2", "c-pleine")])
    cartes = {c["id"]: c for sd in v["domaines"][0]["sous_domaines"] for c in sd["cartes"]}
    assert cartes["c-pleine"]["capacites"] == ["a", "z"] and not cartes["c-pleine"]["manque"]
    assert cartes["c-pleine"]["briques"] == ["b1", "b2"]
    assert cartes["c-vide"]["manque"] is True


def test_manques_liste_les_cartes_vides_avec_pistes():
    v = intentions.arbre(TAX, [_cap("a", "b1", "c-pleine")])
    m = intentions.manques(v)
    assert [x["id"] for x in m] == ["c-vide"]
    assert m[0]["pistes"] == [{"nom": "Outil X"}] and m[0]["domaine"] == "Domaine 1"


def test_capacite_sans_carte_est_non_classee_sans_erreur():
    v = intentions.arbre(TAX, [_cap("a", "b1"), _cap("b", "b1", "c-pleine")])
    assert v["non_classees"] == {"total": 1, "briques": ["b1"]}


def test_carte_inconnue_signalee_et_non_classee():
    v = intentions.arbre(TAX, [_cap("a", "b1", "inexistante")])
    assert v["cartes_inconnues"] == {"inexistante": 1}
    assert v["non_classees"]["total"] == 1


def test_resume_compact_et_filtre_domaine():
    v = intentions.arbre(TAX, [_cap("a", "b1", "c-pleine")])
    r = intentions.resume(v)
    vide = [c for c in r["domaines"][0]["cartes"] if c["id"] == "c-vide"][0]
    assert vide["capacites"].startswith("MANQUE")
    assert r["manques"] == ["Vide"]
    assert intentions.resume(v, "DOMAINE 1")["domaines"][0]["id"] == "d1"
    assert intentions.resume(v, "inconnu")["domaines"] == []


if __name__ == "__main__":
    for nom, f in list(globals().items()):
        if nom.startswith("test_"):
            f()
    print("✅ TOUS LES TESTS PASSENT")
