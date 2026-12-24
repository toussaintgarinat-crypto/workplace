"""Identité Cloudflare Access : reconnue seulement si la preuve signée est valide."""
import asyncio
import os
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwk, jwt

os.environ.setdefault("VAULT_SECRET", "test-secret-0123456789")
os.environ.setdefault("GATEWAY_KEY", "test")

import auth  # noqa: E402


def _cle():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.PEM,
                                      serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return pem, jwk.construct(pub, "RS256").to_dict() | {"kid": "k1"}


PEM, JWK = _cle()


class Requete:
    def __init__(self, jeton=None):
        self.headers = {"cf-access-jwt-assertion": jeton} if jeton else {}
        self.cookies = {}


def jeton(pem=PEM, **remplace):
    claims = {"aud": ["aud-1"], "iss": "https://equipe.example", "email": "Moi@Example.org",
              "exp": int(time.time()) + 60} | remplace
    return jwt.encode(claims, pem, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "CF_ACCESS", {"equipe": "equipe.example", "aud": "aud-1",
                                            "email": "moi@example.org", "sub": "sub-proprio"})
    monkeypatch.setattr(auth, "_jwks_access", lambda: {"keys": [JWK]})


def test_preuve_valide_ouvre_la_session_du_proprietaire():
    assert asyncio.run(auth.exiger_session(Requete(jeton())))["sub"] == "sub-proprio"
    assert auth.sub_session_optionnel(Requete(jeton())) == "sub-proprio"


@pytest.mark.parametrize("mauvais", [
    jeton(aud=["autre-application"]),
    jeton(iss="https://pirate.example"),
    jeton(email="intrus@example.org"),
    jeton(exp=int(time.time()) - 10),
    jeton(pem=_cle()[0]),          # signé par une autre clé
    "n-importe-quoi",
])
def test_preuve_invalide_refusee(mauvais):
    assert auth.sub_session_optionnel(Requete(mauvais)) is None


def test_desactive_sans_configuration(monkeypatch):
    monkeypatch.setattr(auth, "CF_ACCESS", {"equipe": "", "aud": "", "email": "", "sub": ""})
    assert auth.sub_session_optionnel(Requete(jeton())) is None
