"""S286 — les relances portent sur le reste dû."""
import datetime
import types
from decimal import Decimal as D

from app import relances

J = datetime.date(2027, 2, 15)


def _doc():
    return types.SimpleNamespace(id="x", pole_id=None, numero="N", client_nom="C", client_email="c@x.fr",
                                 date_echeance="2027-01-01", total_ttc=D("100.00"))


def test_montant_relance_est_le_reste_du():
    assert relances._candidat(_doc(), J, D("40.00"))["montant_ttc"] == 40.0
    assert relances._candidat(_doc(), J)["montant_ttc"] == 100.0


def test_rien_a_relancer_si_tout_est_encaisse():
    assert relances._candidat(_doc(), J, D("0.00")) is None
