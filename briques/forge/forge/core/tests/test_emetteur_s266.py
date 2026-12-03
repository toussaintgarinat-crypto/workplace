"""S266 — plusieurs structures : identité d'émetteur, numérotation par structure, e-mails signés."""
import datetime

import pytest

from app import email as email_mod
from app import emetteur as em


class _Res:
    def __init__(self, vals):
        self._v = vals

    def scalars(self):
        return self

    def all(self):
        return self._v


class _Session:
    def __init__(self, numeros):
        self.numeros = numeros

    async def execute(self, _stmt):
        return _Res(self.numeros)


ANNEE = datetime.datetime.utcnow().year


@pytest.mark.asyncio
async def test_numerotation_historique_inchangee_sans_structure():
    assert await em.prochain_numero(_Session([]), "facture", "u", None) == f"FACT-{ANNEE}-0001"
    assert await em.prochain_numero(_Session(["FACT-2026-0001", "FACT-2026-0002"]), "facture", "u", None) == f"FACT-{ANNEE}-0003"
    assert await em.prochain_numero(_Session([]), "devis", "u", None) == f"DEVIS-{ANNEE}-0001"


@pytest.mark.asyncio
async def test_une_suite_par_structure_sans_melange():
    numeros = ["FACT-2026-0001", "FACT-ABC-2026-0001", "FACT-ABC-2026-0002", "FACT-XYZ-2026-0001"]
    assert await em.prochain_numero(_Session(numeros), "facture", "u", "ABC") == f"FACT-ABC-{ANNEE}-0003"
    assert await em.prochain_numero(_Session(numeros), "facture", "u", "XYZ") == f"FACT-XYZ-{ANNEE}-0002"
    assert await em.prochain_numero(_Session(numeros), "facture", "u", "NEW") == f"FACT-NEW-{ANNEE}-0001"
    # la suite historique (sans préfixe) ne voit pas les numéros de structure
    assert await em.prochain_numero(_Session(numeros), "facture", "u", None) == f"FACT-{ANNEE}-0002"


@pytest.mark.asyncio
async def test_max_plus_un_pas_nombre_plus_un():
    """Supprimer un brouillon au milieu ne doit pas faire réémettre un numéro déjà donné."""
    assert await em.prochain_numero(_Session(["FACT-ABC-2026-0001", "FACT-ABC-2026-0003"]), "facture", "u", "ABC") == f"FACT-ABC-{ANNEE}-0004"


@pytest.mark.asyncio
async def test_suite_continue_d_une_annee_sur_l_autre():
    assert await em.prochain_numero(_Session(["FACT-ABC-2025-0007"]), "facture", "u", "ABC") == f"FACT-ABC-{ANNEE}-0008"


def test_prefixe_explicite_sinon_initiales():
    assert em.prefixe_numerotation(None) is None
    assert em.prefixe_numerotation({"venture_nom": "Atelier Bois Durable"}) == "ABD"
    assert em.prefixe_numerotation({"venture_nom": "X", "prefixe_facture": "lg-mac"}) == "LGMAC"
    assert em.prefixe_numerotation({"venture_nom": "Zeta", "prefixe_facture": "trop-long-prefixe"}) == "Z"  # invalide → initiales


def test_mentions_obligatoires():
    assert em.manquants(None) == []  # pas de structure : rien d'exigé (comportement historique)
    assert em.manquants({"raison_sociale": "ACME", "siret": "123", "adresse": "1 rue"}) == []
    assert set(em.manquants({"raison_sociale": "ACME"})) == {"siret", "adresse"}
    assert em.manquants({"raison_sociale": "  ", "siret": "1", "adresse": "x"}) == ["raison_sociale"]


def test_bloc_et_enveloppe_signent_au_nom_de_la_structure():
    e = {"raison_sociale": "ACME <SAS>", "siret": "12345678901234", "adresse": "1 rue X", "ville": "Toulouse",
         "tva_intracom": "FR12345678901", "mention_tva": "TVA non applicable, art. 293 B du CGI"}
    sujet, corps = email_mod.template_facture_emise(client="Client", numero="FACT-ACM-2026-0001",
                                                    montant_ttc=120, echeance="2027-01-01", emetteur=e)
    assert "ACME &lt;SAS&gt;" in corps and "<SAS>" not in corps          # échappé
    assert "SIRET 12345678901234" in corps and "art. 293 B" in corps
    assert "⚡ Forge" not in corps


def test_sans_structure_l_enveloppe_historique_reste_forge():
    _, corps = email_mod.template_facture_emise(client="C", numero="FACT-2026-0001", montant_ttc=1)
    assert "⚡ Forge" in corps and "SIRET" not in corps
    _, relance = email_mod.template_relance(client="C", numero="N", montant_ttc=1, niveau=7)
    assert "⚡ Forge" in relance
    _, relance_s = email_mod.template_relance(client="C", numero="N", montant_ttc=1, niveau=7,
                                              emetteur={"raison_sociale": "ACME"})
    assert "ACME" in relance_s and "⚡ Forge" not in relance_s
