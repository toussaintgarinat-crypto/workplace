"""Rail Stripe sur Accounts v2 (S274). Stripe ne recommande plus `POST /v1/accounts` pour les
nouvelles plateformes (et le refuse sur les comptes récents). Aucun appel réseau : on remplace
la couture `_v2` par un faux et on vérifie la FORME des requêtes et la lecture du statut."""
import pytest

import domaine
import fournisseurs


class _Faux(fournisseurs.Stripe):
    """Stripe sans SDK ni réseau : enregistre les appels v2 et rend des réponses scriptées."""

    def __init__(self, reponses):
        self.appels = []
        self._reponses = list(reponses)

    def _v2(self, methode, url, **params):
        self.appels.append((methode, url, params))
        return self._reponses.pop(0)


def test_creer_compte_utilise_v2_avec_configuration_recipient_et_responsabilites_plateforme():
    s = _Faux([{"id": "acct_v2_1"}])
    res = s.creer_compte({"nom": "27 Vin Cep't", "email": "chef@resto.test", "pays": "FR",
                          "solution": "sol-a"})
    assert res == {"ref_externe": "acct_v2_1", "statut": domaine.COMPTE_INCOMPLET}
    methode, url, p = s.appels[0]
    assert (methode, url) == ("post", "/v2/core/accounts")
    assert p["contact_email"] == "chef@resto.test"
    assert p["display_name"] == "27 Vin Cep't"
    assert p["identity"]["country"] == "fr"
    # Destination charges : la plateforme assume pertes et frais, le vendeur a un tableau de
    # bord « express », et il doit pouvoir RECEVOIR des transferts.
    assert p["dashboard"] == "express"
    assert p["defaults"]["responsibilities"] == {"fees_collector": "application",
                                                "losses_collector": "application"}
    cap = p["configuration"]["recipient"]["capabilities"]["stripe_balance"]["stripe_transfers"]
    assert cap == {"requested": True}
    assert p["metadata"]["solution"] == "sol-a"


def test_creer_compte_sans_email_utilise_le_contact_par_defaut_de_la_plateforme(monkeypatch):
    monkeypatch.setenv("PAIEMENTS_EMAIL_DEFAUT", "contact@plateforme.test")
    s = _Faux([{"id": "acct_v2_2"}])
    s.creer_compte({"nom": "Resto sans mail", "email": "", "pays": "FR"})
    assert s.appels[0][2]["contact_email"] == "contact@plateforme.test"


def test_creer_compte_sans_aucun_email_refuse_clairement(monkeypatch):
    monkeypatch.delenv("PAIEMENTS_EMAIL_DEFAUT", raising=False)
    s = _Faux([])
    with pytest.raises(ValueError, match="email"):
        s.creer_compte({"nom": "Resto sans mail", "email": ""})
    assert s.appels == []          # rien n'est envoyé à Stripe


def test_lien_onboarding_utilise_les_account_links_v2():
    s = _Faux([{"url": "https://connect.stripe.com/setup/abc"}])
    lien = s.lien_onboarding({"id": "cpt_1", "ref_externe": "acct_v2_1"})
    assert lien == {"url": "https://connect.stripe.com/setup/abc", "mode": "stripe"}
    methode, url, p = s.appels[0]
    assert (methode, url) == ("post", "/v2/core/account_links")
    assert p["account"] == "acct_v2_1"
    onb = p["use_case"]["account_onboarding"]
    assert p["use_case"]["type"] == "account_onboarding"
    assert "configurations" not in onb      # champ refusé par Stripe (vérifié en réel)
    assert onb["return_url"].endswith("/comptes-connectes/cpt_1")
    assert onb["refresh_url"].endswith("/comptes-connectes/cpt_1/onboarding")


def _compte_avec(statut_transferts):
    return {"id": "acct_v2_1", "configuration": {"recipient": {"capabilities": {
        "stripe_balance": {"stripe_transfers": {"status": statut_transferts}}}}}}


def test_statut_actif_seulement_si_la_capacite_de_transfert_est_active():
    s = _Faux([_compte_avec("active")])
    etat = s.statut_compte({"ref_externe": "acct_v2_1"})
    assert etat == {"statut": domaine.COMPTE_ACTIF, "peut_encaisser": True}
    methode, url, p = s.appels[0]
    assert (methode, url) == ("get", "/v2/core/accounts/acct_v2_1")
    assert "configuration.recipient" in p["include"]


@pytest.mark.parametrize("statut", ["pending", "restricted", "unsupported", None])
def test_statut_incomplet_tant_que_la_capacite_nest_pas_active(statut):
    s = _Faux([_compte_avec(statut)])
    etat = s.statut_compte({"ref_externe": "acct_v2_1"})
    assert etat == {"statut": domaine.COMPTE_INCOMPLET, "peut_encaisser": False}


def test_statut_tolere_une_reponse_sans_configuration():
    s = _Faux([{"id": "acct_v2_1"}])
    assert s.statut_compte({"ref_externe": "acct_v2_1"})["peut_encaisser"] is False


def test_le_secret_nest_jamais_dans_la_reponse_ni_les_appels():
    s = _Faux([{"id": "acct_v2_1"}])
    s.creer_compte({"nom": "X", "email": "a@b.test"})
    assert "sk_" not in repr(s.appels) and "rk_" not in repr(s.appels)


def test_route_creation_compte_refuse_en_422_si_le_fournisseur_exige_un_email(monkeypatch):
    from fastapi.testclient import TestClient
    import main

    class _Exige:
        def creer_compte(self, infos):
            raise ValueError("email requis : Stripe exige un contact")

    monkeypatch.setattr(main.fournisseurs, "fournisseur", lambda: _Exige())
    r = TestClient(main.app).post("/comptes-connectes", headers={"X-API-Key": "sol-422"},
                                  json={"nom": "Sans mail"})
    assert r.status_code == 422 and "email" in r.json()["detail"]


def test_v2_lit_la_reponse_stripe_du_sdk_12_corps_json_dans_data():
    class _Reponse:                      # forme de `StripeResponse` (SDK 12) : pas de to_dict
        data = '{"id": "acct_v2_9"}'

    class _Client:
        def raw_request(self, methode, url, **params):
            return _Reponse()

    s = fournisseurs.Stripe.__new__(fournisseurs.Stripe)
    s._client_v2 = _Client()
    assert s._v2("get", "/v2/core/accounts/acct_v2_9") == {"id": "acct_v2_9"}


def test_v2_accepte_aussi_un_corps_deja_decode():
    class _Reponse:
        data = {"id": "acct_v2_8"}       # le SDK 12 renvoie le corps déjà décodé

    class _Client:
        def raw_request(self, methode, url, **params):
            return _Reponse()

    s = fournisseurs.Stripe.__new__(fournisseurs.Stripe)
    s._client_v2 = _Client()
    assert s._v2("get", "/v2/core/accounts/acct_v2_8") == {"id": "acct_v2_8"}
