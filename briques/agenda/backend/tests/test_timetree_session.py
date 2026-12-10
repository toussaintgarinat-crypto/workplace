"""La session TimeTree est réutilisée (chaque login = un mail « new sign-in »)."""
from services import timetree_client as tc


def _prep(monkeypatch):
    tc._SESSIONS.clear()
    logins = []
    monkeypatch.setattr(tc, "_login", lambda e, p: logins.append(1) or f"sid{len(logins)}")
    return logins


def test_une_seule_connexion_pour_plusieurs_synchros(monkeypatch):
    logins = _prep(monkeypatch)
    monkeypatch.setattr(tc, "_fetch", lambda sid, cid: {"events": [], "labels": {}})
    for _ in range(3):
        tc.fetch("a@b.c", "pw", "1")
    assert len(logins) == 1


def test_session_expiree_reconnecte_une_fois(monkeypatch):
    logins = _prep(monkeypatch)
    appels = []

    def fake(sid, cid):
        appels.append(sid)
        if sid == "sid1" and len(appels) > 1:
            raise tc.TimeTreeError("expirée")
        return {"events": [], "labels": {}}

    monkeypatch.setattr(tc, "_fetch", fake)
    tc.fetch("a@b.c", "pw", "1")   # login 1
    tc.fetch("a@b.c", "pw", "1")   # sid1 expirée → login 2
    assert len(logins) == 2 and appels[-1] == "sid2"
