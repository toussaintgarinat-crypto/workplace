import pytest

from domaine import bases_devis, echeancier, empreinte, verifier


def test_bases_par_taux_en_centimes():
    lignes = [{"quantite": 2, "prixUnitaire": 500.005, "tva": 20},
              {"quantite": 1, "prixUnitaire": 33.33, "tva": 5.5},
              {"prixUnitaire": 10}]
    assert bases_devis(lignes, 0) == {"20": 100001, "5.5": 3333, "0": 1000}


def test_site_40_60_au_centime():
    assert [e["montant_cents"] for e in echeancier("site", {"0": 100001})] == [40000, 60001]


def test_somme_fausse_refusee():
    with pytest.raises(ValueError):
        verifier([{"ht_cents": 5, "condition": "accord"}], {"0": 6})


@pytest.mark.parametrize("etapes", [
    [],
    [{"ht_cents": 0, "condition": "accord"}, {"ht_cents": 6, "condition": "accord"}],
    [{"ht_cents": 6, "condition": "date"}],
    [{"ht_cents": 6, "condition": "date", "date_due": "demain"}],
    [{"ht_cents": 6, "condition": "quand"}],
])
def test_etapes_invalides_refusees(etapes):
    with pytest.raises(ValueError):
        verifier(etapes, {"0": 6})


@pytest.mark.parametrize("modele", ["lots", "etale", "autre"])
def test_modele_sans_lignes_ou_inconnu_refuse(modele):
    with pytest.raises(ValueError):
        echeancier(modele, {"0": 100})


def test_deux_taux_ht_exact_par_taux():
    e = echeancier("site", {"20": 100001, "5.5": 3333})
    assert {t: sum(x["parts"][t] for x in e) for t in ("20", "5.5")} == {"20": 100001, "5.5": 3333}
    assert all(sum(x["parts"].values()) == x["ht_cents"] for x in e)
    assert all(x["montant_cents"] == x["ht_cents"] + x["tva_cents"] for x in e)


def test_petites_etapes_jamais_de_part_negative():
    lignes = [{"libelle": str(i), "ht_cents": 1, "condition": "accord"} for i in range(6)]
    e = echeancier("lots", {"20": 2, "10": 2, "5.5": 2}, lignes)
    assert all(v >= 0 for x in e for v in x["parts"].values())
    assert all(sum(x["parts"].values()) == 1 for x in e)


def test_tva_arrondie_par_taux_demi_superieur():
    e = echeancier("lots", {"5.5": 100}, [{"libelle": "a", "ht_cents": 100, "condition": "accord"}])
    assert (e[0]["tva_cents"], e[0]["montant_cents"]) == (6, 106)


def test_empreinte_ignore_l_ordre_des_cles():
    assert empreinte({"a": 1, "b": 2}) == empreinte({"b": 2, "a": 1}) != empreinte({"a": 1, "b": 3})
