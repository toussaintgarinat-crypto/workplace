"""PDF de facture : mentions obligatoires, échappement, rattachement à la structure."""
import types

import pytest
from fastapi import HTTPException

from app import delegation
from app import facture_pdf as fp
from app.routers import facturation as fac

EM = {"raison_sociale": "Jean Test EI - Marque", "siret": "12345678900011", "adresse": "1 rue X",
      "code_postal": "66000", "ville": "Perpignan", "tva_intracom": "FR12345678901"}


def _doc(**kw):
    base = dict(type="facture", numero="FACT-YOP-2027-0001", client_nom="ACME", client_adresse="2 rue Y",
                lignes='[{"description":"Audit","quantite":2,"prixUnitaire":100,"tva":20},'
                       '{"description":"Livre","quantite":1,"prixUnitaire":10,"tva":5.5}]',
                total_ht=210, total_tva=40.55, total_ttc=250.55, tva_taux=20, notes="", conditions="Paiement à 30 jours",
                date_emission="2027-03-10", date_echeance="", created_at=None)
    return types.SimpleNamespace(**{**base, **kw})


def test_facture_porte_les_mentions_obligatoires():
    h = fp.contenu_html(_doc(), EM)
    for attendu in ("FACT-YOP-2027-0001", "10/03/2027", "09/04/2027", "Jean Test EI - Marque", "12345678900011",
                    "FR12345678901", "ACME", "2 rue Y", "210,00 €", "TVA 20 %", "40,00 €", "TVA 5,5 %", "0,55 €",
                    "250,55 €", "40 €", "taux d'intérêt légal", "escompte"):
        assert attendu in h, attendu


def test_devis_sans_penalites_ni_echeance():
    h = fp.contenu_html(_doc(type="devis"), EM)
    assert "Devis" in h and "Bon pour accord" in h
    assert "recouvrement" not in h and "Échéance" not in h


def test_saisie_echappee_et_bloc_html_non_rompu():
    h = fp.contenu_html(_doc(client_nom='<img src="http://x/y">', notes="a\n\n# titre"), EM)
    assert "<img" not in h
    assert "\n\n" not in h  # une ligne vide sortirait du bloc HTML et repasserait en Markdown


def test_mentions_manquantes():
    assert fp.manquants(_doc(), EM) == []
    assert fp.manquants(_doc(), None) == ["structure émettrice"]
    sans = {k: v for k, v in EM.items() if k != "tva_intracom"}
    assert fp.manquants(_doc(), sans) == ["numéro de TVA intracommunautaire"]
    assert fp.manquants(_doc(type="devis"), sans) == []
    assert fp.manquants(_doc(client_adresse=""), EM) == ["adresse du client"]


class _Res:
    def __init__(self, v):
        self.v = v

    def scalars(self):
        return self

    def all(self):
        return self.v


class _Session:
    def __init__(self, *resultats):
        self.r = list(resultats)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, _s):
        return _Res(self.r.pop(0))


VID = "11111111-1111-1111-1111-111111111111"


def _compte(sub):
    return types.SimpleNamespace(sub=sub)


def test_partage_desactive_par_defaut(monkeypatch):
    monkeypatch.delenv("FORGE_DELEGATIONS", raising=False)
    assert delegation.ids_visibles(_compte("moi")) == ["moi"]


def test_partage_a_sens_unique(monkeypatch):
    monkeypatch.setenv("FORGE_DELEGATIONS", "moi:assistant, autre:x,malforme")
    assert delegation.ids_visibles(_compte("moi")) == ["moi", "assistant"]
    assert delegation.ids_visibles(_compte("assistant")) == ["assistant"]
    assert delegation.ids_visibles(_compte("inconnu")) == ["inconnu"]


@pytest.mark.asyncio
async def test_pole_commercial_et_proprietaire_de_la_structure(monkeypatch):
    v = types.SimpleNamespace(owner_id="assistant")
    autre = types.SimpleNamespace(id="a", type="ops")
    vente = types.SimpleNamespace(id="b", type="sales")
    monkeypatch.setattr(fac, "SessionLocal", lambda: _Session([v], [autre, vente]))
    # le document appartient au propriétaire de la structure : une seule suite de numéros
    assert await fac._pole_de_structure(VID, ["moi", "assistant"]) == ("b", "assistant")


@pytest.mark.asyncio
async def test_structure_d_un_autre_compte_refusee(monkeypatch):
    monkeypatch.setattr(fac, "SessionLocal", lambda: _Session([]))
    with pytest.raises(HTTPException) as e:
        await fac._pole_de_structure(VID, ["moi"])
    assert e.value.status_code == 404
