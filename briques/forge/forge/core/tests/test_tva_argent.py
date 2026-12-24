"""S286 — montants de facturation en décimales exactes."""
import datetime
import json
import types
import uuid
from decimal import Decimal as D

from app import relances, serde
from app.routers import facturation as fac
from app.tva import argent


def test_tva_arrondie_par_taux():
    l = [{"quantite": 1, "prixUnitaire": 0.07, "tva": 20}] * 3
    assert argent.totaux(l, 20) == (D("0.21"), D("0.04"), D("0.25"))


def test_grands_montants_exacts_et_chaines():
    assert argent.totaux([{"quantite": "1", "prixUnitaire": "123456.78", "tva": 20}], 20) \
        == (D("123456.78"), D("24691.36"), D("148148.14"))


def test_valeurs_absentes_ou_illisibles_comptent_zero():
    assert argent.totaux([{"description": "x"}, {"quantite": "abc", "prixUnitaire": 5}], 20)[0] == D("0.00")


def _doc(**kw):
    base = dict(id=uuid.uuid4(), user_id="u", pole_id=None, numero="N", type="facture", client_nom="C",
                client_email="c@x.fr", client_adresse="", lignes="[]", total_ht=D("123456.78"),
                total_tva=D("24691.36"), total_ttc=D("148148.14"), tva_taux=D("20.00"), statut="payée",
                notes="", conditions="", date_emission="", date_echeance="2027-01-01", date_paiement="",
                created_at=None, updated_at=None)
    return types.SimpleNamespace(**{**base, **kw})


def test_api_rend_le_montant_au_centime():
    d = serde.facture_doc(_doc())
    assert d["totalTtc"] == 148148.14 and d["totalHt"] == 123456.78
    json.dumps(d)


class _Session:
    def __init__(self, docs):
        self.docs = docs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, _s):
        return types.SimpleNamespace(scalars=lambda: types.SimpleNamespace(all=lambda: self.docs), all=lambda: [])


async def test_stats_additionnent_des_decimaux(monkeypatch):
    monkeypatch.setattr(fac, "SessionLocal", lambda: _Session([_doc(), _doc(statut="envoyée")]))
    r = await fac.list_docs(None, types.SimpleNamespace(sub="u"))
    assert r["stats"]["caTotal"] == 148148.14 and r["stats"]["caEnAttente"] == 148148.14
    json.dumps(r)


def test_relance_avec_un_total_decimal(monkeypatch, tmp_path):
    monkeypatch.setattr(relances, "DB_PATH", str(tmp_path / "r.db"))
    c = relances._candidat(_doc(), datetime.date(2027, 2, 15))
    relances.init_db()
    relances._journaliser("f", 30, numero="N", client="C", email="e", montant=c["montant_ttc"])
    assert relances.journal_lister()[0]["montant"] == 148148.14
