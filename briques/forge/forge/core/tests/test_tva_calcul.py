"""S286 — seuils, prorata, dépassement et états (calcul pur)."""
from datetime import date
from decimal import Decimal as D

from app.tva import calcul as c

DEB = date(2027, 3, 3)


def r(j, m, n="services"):
    return c.Recette(j, D(m), n)


def test_prorata_annee_de_creation():
    s = c.seuils_applicables(2027, DEB)
    assert (s.base_services, s.majore_services) == (D("31232.88"), D("34356.16"))
    assert (s.base_ventes, s.majore_ventes) == (D("70794.52"), D("77873.97"))
    assert c.seuils_applicables(2028, DEB).base_services == D("37500")


def test_annee_sans_entree_est_signalee():
    assert c.seuils_annee(2026)[1] is True
    s, verifie = c.seuils_annee(2029)
    assert s.majore_services == D("41250") and verifie is False


def test_majore_strict_tva_le_jour_meme():
    egal = [r(date(2027, 6, 1), "34356.16")]
    assert c.date_tva_due(egal, DEB) == date(2028, 1, 1)  # base dépassée, majoré seulement atteint
    assert c.date_tva_due(egal + [r(date(2027, 7, 2), "0.01")], DEB) == date(2027, 7, 2)


def test_base_depassee_tva_au_1er_janvier_base_atteinte_non():
    assert c.date_tva_due([r(date(2027, 6, 1), "32000")], DEB) == date(2028, 1, 1)
    assert c.date_tva_due([r(date(2027, 6, 1), "31232.88")], DEB) is None


def test_changement_d_annee_remet_le_cumul_a_zero():
    rs = [r(date(2028, 12, 31), "30000"), r(date(2029, 1, 1), "100")]
    assert c.cumul(rs, 2029) == (D("100"), D("100"))
    assert c.date_tva_due(rs, DEB) is None


def test_alertes_et_mixte():
    assert c.alertes([r(date(2027, 5, 1), "25400")], 2027, DEB) == ["base_80"]
    rs = [r(date(2028, 5, 1), "38000"), r(date(2028, 5, 2), "1000", "ventes")]
    assert c.alertes(rs, 2028, DEB) == ["base_80", "base_90", "base_100"]
    assert c.alertes([r(date(2028, 1, 2), "90000", "ventes")], 2028, DEB)[-1] == "base_100"
    assert "majore" in c.alertes([r(date(2028, 1, 2), "94000", "ventes")], 2028, DEB)


def test_prestation_anterieure_au_depassement():
    assert c.regime(date(2027, 7, 1), None, date(2027, 7, 2)) == "franchise"
    assert c.regime(date(2027, 7, 2), None, date(2027, 7, 2)) == "bloque"
    assert c.regime(date(2027, 7, 3), date(2027, 7, 2), date(2027, 7, 2)) == "tva"
    assert c.regime(date(2027, 7, 1), date(2027, 7, 2), date(2027, 7, 2)) == "franchise"


def test_etats():
    jour = date(2027, 6, 1)
    peu, alerte, trop = [r(jour, "100")], [r(jour, "26000")], [r(jour, "35000")]
    assert c.etat("franchise", None, False, peu, DEB, jour) == "FRANCHISE_BASE"
    assert c.etat("franchise", None, False, alerte, DEB, jour) == "ALERTE_SEUIL"
    assert c.etat("franchise", None, False, trop, DEB, jour) == "TRANSITION_MANUELLE"
    assert c.etat("franchise", None, True, peu, DEB, jour) == "TRANSITION_MANUELLE"
    assert c.etat("assujetti", jour, False, peu, DEB, jour) == "ASSUJETTI_TVA"


def test_date_d_effet_trop_tardive_ne_blanchit_pas_la_periode_due():
    assert c.regime(date(2027, 7, 5), date(2027, 7, 10), date(2027, 7, 2)) == "bloque"
