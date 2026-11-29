import json

import httpx
import pytest

from faux_glitchtip import faux
from glitchtip import ErreurGlitchTip, GlitchTip

# Formes réelles mesurées sur GlitchTip 6.2.6 (docs/s249/spike-glitchtip.md)
ISSUE = {"id": "7", "title": "RuntimeError: Timeout après 31s pour jean@x.fr", "culprit": "",
         "level": "error", "status": "unresolved", "count": "12", "userCount": 0,
         "shortId": "CALENDRIER-FAMILIAL-7", "permalink": "http://glitchtip.test/x/7",
         "metadata": {"type": "RuntimeError", "value": "Timeout", "filename": "agenda.py"},
         "firstSeen": "2026-11-27T20:50:34.709Z", "lastSeen": "2026-11-27T21:00:00.123Z",
         "project": {"id": "1", "slug": "calendrier-familial", "name": "calendrier-familial"}}
EVENT = {
    "eventID": "e1", "groupID": "7", "id": "e1", "title": "RuntimeError: Timeout",
    "message": "Timeout pour jean@x.fr", "culprit": "agenda.py in charger",
    "contexts": None, "sdk": {"name": "sentry.python", "version": "2.0"},
    "metadata": {"type": "RuntimeError"}, "dateCreated": "2026-11-27T20:50:34.709Z",
    "tags": [{"key": "user.email", "value": "a@b.fr"}, {"key": "level", "value": "error"}],
    "user": {"id": "42", "email": "a@b.fr", "ip_address": "8.8.8.8"},
    "entries": [
        {"type": "exception", "data": {"values": [{
            "type": "RuntimeError", "value": "Timeout pour jean@x.fr",
            "stacktrace": {"frames": [{"filename": "agenda.py", "function": "charger", "lineno": 42,
                                       "vars": {"password": "hunter2", "n": 3}}]}}]}},
        {"type": "request", "data": {
            "url": "http://app/agenda", "method": "GET",
            "headers": [["Authorization", "Token zz"], ["Cookie", "sid=abc"], ["X-Api-Key", "k1"],
                        ["Accept", "json"]],
            "cookies": [["sid", "abc"]], "data": {"password": "hunter2xx"},
            "env": {"REMOTE_ADDR": "8.8.8.8"}}},
    ],
}


def _g(**kw):
    return GlitchTip("http://glitchtip.test", "jeton-de-test",
                     transport=faux([ISSUE], {"7": EVENT}, **kw))


def test_issues_normalisees_et_masquees():
    [i] = _g().issues("calendrier-familial")
    assert i["source_id"] == "7" and i["occurrences"] == 12 and i["utilisateurs"] == 0
    assert i["niveau"] == "error" and i["premier_vu"] == "2026-11-27T20:50:34.709Z"
    assert i["dernier_vu"] == "2026-11-27T21:00:00.123Z" and i["culprit"] == ""
    assert "jean@x.fr" not in i["titre"] and "Timeout" in i["titre"]


def test_evenement_masque():
    ev = _g().dernier_evenement("7")
    s = json.dumps(ev)
    for secret in ("a@b.fr", "8.8.8.8", "Token zz", "abc", "jean@x.fr", "hunter2xx", "k1", "hunter2"):
        assert secret not in s, secret
    assert "agenda.py" in s and "42" in s
    assert ev["contexts"] is None
    fr = ev["entries"][0]["data"]["values"][0]["stacktrace"]["frames"][0]
    assert fr["lineno"] == 42 and fr["filename"] == "agenda.py" and fr["function"] == "charger"
    assert fr["vars"]["password"] == "***" and fr["vars"]["n"] == 3
    assert ["Accept", "json"] in ev["entries"][1]["data"]["headers"]


def test_evenement_inconnu_renvoie_none():
    assert _g().dernier_evenement("999") is None


def test_projet_inconnu_liste_vide():
    assert _g().issues("projet-inconnu") == []


def test_valeurs_bornees():
    bizarre = dict(ISSUE, level="<script>", count="abc", userCount=-4)
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([bizarre], {}))
    [i] = g.issues("calendrier-familial")
    assert i["niveau"] == "error" and i["occurrences"] == 0 and i["utilisateurs"] == 0


def test_titre_borne():
    long = dict(ISSUE, title="E" * 1000, culprit="c" * 1000)
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([long], {}))
    [i] = g.issues("calendrier-familial")
    assert len(i["titre"]) <= 300 and len(i["culprit"]) <= 300


def test_evenement_trop_gros_est_tronque():
    gros = {"eventID": "e", "extra": {"champ%d" % i: "valeur banale " * 15 for i in range(500)}}
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([ISSUE], {"7": gros}))
    ev = g.dernier_evenement("7")
    assert len(json.dumps(ev)) <= 21000 and ev.get("tronque") is True


def test_sans_jeton_valide_message_fixe_sans_fuite():
    g = GlitchTip("http://glitchtip.test", "MAUVAIS-JETON", transport=faux([ISSUE], {}))
    with pytest.raises(ErreurGlitchTip) as e:
        g.issues("calendrier-familial")
    assert "MAUVAIS-JETON" not in str(e.value) and "401" in str(e.value)


def test_serveur_injoignable_message_fixe():
    def boum(req):
        raise httpx.ConnectError("refusé http://glitchtip.test avec jeton-de-test")
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=httpx.MockTransport(boum))
    with pytest.raises(ErreurGlitchTip) as e:
        g.issues("calendrier-familial")
    assert "jeton-de-test" not in str(e.value)


def test_slug_applicatif_valide():
    with pytest.raises(ErreurGlitchTip):
        _g().issues("../etc/passwd")


def test_requete_envoie_le_jeton_en_en_tete_jamais_en_url():
    vus = []

    def h(req):
        vus.append(req)
        return httpx.Response(200, json=[])
    GlitchTip("http://glitchtip.test", "jeton-de-test", transport=httpx.MockTransport(h)).issues("calendrier-familial")
    assert vus[0].headers["authorization"] == "Bearer jeton-de-test" and "jeton-de-test" not in str(vus[0].url)


def test_evenement_trop_gros_riche_en_guillemets_reste_borne_apres_serialisation():
    gros = {"eventID": "e", "extra": [{"k": "v"} for _ in range(5000)]}
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([ISSUE], {"7": gros}))
    ev = g.dernier_evenement("7")
    assert ev["tronque"] is True
    assert len(json.dumps(ev)) <= 21000
    assert len(json.dumps({"tronque": True, "extrait": ev["extrait"]})) <= 20000


@pytest.mark.parametrize("corps", [[1, 2], "str", 5])
def test_evenement_non_dict_illisible(corps):
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([ISSUE], {"7": corps}))
    with pytest.raises(ErreurGlitchTip, match="illisible"):
        g.dernier_evenement("7")


def test_dates_nulles_chaine_vide():
    i = dict(ISSUE, firstSeen=None, lastSeen=None)
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([i], {}))
    [r] = g.issues("calendrier-familial")
    assert r["premier_vu"] == "" and r["dernier_vu"] == ""


def test_organisation_invalide():
    with pytest.raises(ErreurGlitchTip, match="organisation invalide"):
        GlitchTip("http://glitchtip.test", "j", organisation="../x")


def test_issues_404_projet_introuvable_leve():
    def h(req):
        return httpx.Response(404)
    g = GlitchTip("http://glitchtip.test", "j", transport=httpx.MockTransport(h))
    with pytest.raises(ErreurGlitchTip, match="projet GlitchTip introuvable"):
        g.issues("calendrier-familial")


def test_issues_projet_inconnu_200_liste_vide():
    # réalité du spike : projet inconnu -> 200 + liste vide
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([], {}))
    assert g.issues("calendrier-familial") == []


def test_titres_d_erreurs_voisines_gardent_deux_empreintes():
    from tickets import empreinte_erreur
    def lis(titre):
        i = dict(ISSUE, title=titre)
        g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=faux([i], {}))
        return g.issues("calendrier-familial")[0]
    a, b = lis("ConnectionRefusedError"), lis("ConnectionResetError")
    assert a["titre"] == "ConnectionRefusedError" and b["titre"] == "ConnectionResetError"
    assert empreinte_erreur("x", a["titre"]) != empreinte_erreur("x", b["titre"])


def test_fermeture_et_contexte():
    with _g() as g:
        assert g.issues("calendrier-familial")
    assert g._client.is_closed


def test_json_tres_imbrique_illisible():
    def h(req):
        return httpx.Response(200, content=("[" * 5000 + "]" * 5000).encode(),
                              headers={"content-type": "application/json"})
    g = GlitchTip("http://glitchtip.test", "jeton-de-test", transport=httpx.MockTransport(h))
    with pytest.raises(ErreurGlitchTip, match="illisible"):
        g.dernier_evenement("7")
