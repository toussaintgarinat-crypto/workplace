"""Masquage des secrets et données personnelles — source UNIQUE (S249a).

Copié dans chaque brique consommatrice par `outils/sync_socle.sh` (ne jamais éditer une copie).
Ordre : du plus spécifique au plus général. Le masquage s'applique au texte COMPLET ; toute
troncature vient APRÈS (sinon un jeton coupé en deux laisse un fragment lisible).
`core/outils.py` garde son propre filtre (résumés d'approbation) : autre usage, autre règle.
"""
import html
import ipaddress
import re
from typing import Callable

_MOTS = r"(?:pass|pwd|secret|token|key|auth|credential|dsn|jwt|private)"
_CLES_JSON = ("pass", "pwd", "secret", "token", "key", "auth", "credential", "dsn", "jwt",
              "private", "cookie", "bearer", "email", "phone", "telephone", "ip_address", "ip",
              "session", "csrf", "username", "mdp")

_RE_URL_IDENTIFIANTS = re.compile(r"((?<![\w+.\-])\w[\w+.\-]*://[^\s:/@]+:)[^\s@/]+(@)")
_RE_DSN = re.compile(r"((?<![\w+.\-])\w[\w+.\-]*://)[0-9a-fA-F]{16,}(@)")
_RE_QUERY_SECRET = re.compile(
    r"([?&](?:token|key|code|state|otp|reset|session|csrf|password|passwd|pwd|secret|sig|signature|auth|apikey|api_key|"
    r"access_token)=)[^&\s#'\"]+", re.IGNORECASE)
_RE_AUTORISATION = re.compile(r"""(\bAuthorization["']?\s*[:=]\s*)[^\r\n]+""", re.IGNORECASE)
_RE_COOKIE = re.compile(r"(\b(?:Set-)?Cookie\s*:\s*)[^\r\n]+", re.IGNORECASE)
_RE_BEARER = re.compile(r"(\bBearer\s+)[^\s'\",;]+", re.IGNORECASE)
# Compromis délibéré : une valeur Basic de moins de 8 caractères base64 reste visible (évite le faux positif « Basic setup »).
_RE_BASIC = re.compile(r"(\bBasic\s+)[A-Za-z0-9+/]{8,}={0,2}")
# Guillemets appariés par rétro-référence : une apostrophe dans une valeur à guillemets doubles
# (et inversement) ne referme pas la valeur. \2 = guillemet de la clé, \3 = celui de la valeur.
# Échappements `\\.` admis dans clé et valeur. Les valeurs tableau/objet sous clé secrète en mode
# texte sont couvertes par `masquer_json` (chemin structuré) ; un retour à la ligne littéral dans
# une valeur n'est pas couvert (choix assumé).
_RE_JSON_SECRET = re.compile(
    r"""((["'])(?:\\.|(?!\2)[^\\\n]){0,128}""" + _MOTS + r"""(?:\\.|(?!\2)[^\\\n]){0,128}\2\s*:\s*(["']))"""
    r"""(?:\\.|(?!\3)[^\\\n])*(\3)""", re.IGNORECASE)
# Secret numérique nu sous clé entre guillemets (vocabulaire restreint : sans token|key|auth,
# `{"max_tokens": 100}` reste lisible). `true`/`null` ne sont pas touchés.
_RE_JSON_SCALAIRE = re.compile(
    r"""((["'])[^"'\n]{0,128}(?:pass|pwd|secret|pin(?![a-z])|credential|private)[^"'\n]{0,128}\2\s*[:=]\s*)"""
    r"""(-?\d[\d.eE+-]*)""", re.IGNORECASE)
# Un nom qui se termine par Error/Exception/Warning/Failed (`KeyError:`, `AuthenticationFailed:`)
# est un type d'exception, pas une clé : lookbehinds placés juste avant le séparateur.
# Clé entre guillemets : une valeur nue (nombre, `{`, `[`) n'est pas un secret chaîne.
_RE_CLE_VALEUR = re.compile(
    r"((?<![\w-])[\w-]*?" + _MOTS + r"""[\w-]{0,64}+(?<!Error)(?<!Exception)(?<!Warning)(?<!Failed)(?:["']\s*[=:]\s*(?![\d{\[]|(?:true|false|null)\b)|\s*[=:]\s*))(?!["']?\*\*\*)"""
    r"""(?:(["'])(?:\\.|(?!\2)[^\\\n])*\2|\S+)""",
    re.IGNORECASE)
# `%40` = `@` encodé en URL. TLD alphabétique exigé : `inflight@1.0.6` n'est pas un e-mail.
_RE_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+(?:@|%40)[\w-]+\.[\w.-]*\.?[A-Za-z]{2,}\b")
_RE_TEL_FR = re.compile(r"(?<![\w.])0\d(?:[ .-]?\d{2}){4}(?!\w)")
_RE_TEL_INTL = re.compile(r"(?<![\w])(?:\+|%2[Bb])\d{1,3}(?:[ .-]?\d{1,4}){2,5}(?!\w)")
_RE_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)")
_RE_IPV6 = re.compile(r"(?<![0-9a-fA-F:])[0-9a-fA-F:]{2,}(?![\w:])")
_RE_JETON_OPAQUE = re.compile(r"[A-Za-z0-9+/=_-]{20,}")
_RE_SEGMENT_LONG = re.compile(r"[A-Za-z0-9_-]{20,}")


def _segment_aleatoire(seg: str) -> bool:
    """Majuscule + minuscule + chiffre mêlés : allure de jeton, pas de nom de dossier."""
    return (len(seg) >= 8 and any(ch.isupper() for ch in seg)
            and any(ch.islower() for ch in seg) and any(ch.isdigit() for ch in seg))


def _jeton(m: re.Match) -> str:
    """Un candidat qui a l'allure d'un CHEMIN reste lisible (`/usr/local/lib/python3`) :
    il contient `/`, ni `+` ni `=`, et chaque segment est court et non aléatoire."""
    t = m.group(0)
    # Compromis : un identifiant SANS chiffre, 100 % lettres/`_`/`-`, de <= 64 caractères
    # (`ConnectionRefusedError`, `synchroniser_evenements_recurrents`) reste lisible : le
    # masquer fusionnait des tickets distincts. Un secret purement alphabétique de >= 20
    # caractères n'est donc plus masqué par cette règle (rare ; les règles à mot-clé le couvrent).
    # Les vrais jetons contiennent des chiffres, `+`, `/` ou `=` : masqués comme avant.
    if len(t) <= 64 and re.fullmatch(r"[A-Za-z_-]+", t):
        return t
    # Décision : une suite purement numérique (>= 20 chiffres) reste lisible : hashes et
    # identifiants numériques ; les secrets à mot-clé restent couverts par les autres règles.
    if t.isdigit():  # suite de chiffres seule (empreinte, identifiant numérique) : pas un jeton
        return t
    if "/" in t and "+" not in t and "=" not in t:
        segments = t.split("/")
        if not any(_segment_aleatoire(s) for s in segments):
            return "/".join(_RE_SEGMENT_LONG.sub("***", s) for s in segments)
    return "***"


def _ip(m: re.Match) -> str:
    """Seules les IP PUBLIQUES (utilisateurs) sont masquées : les adresses LAN, mesh et
    Docker sont de l'infra, utiles au diagnostic."""
    try:
        return "***" if ipaddress.ip_address(m.group(0)).is_global else m.group(0)
    except ValueError:
        return m.group(0)


def _tel_intl(m: re.Match) -> str:
    """Au moins 8 chiffres : écarte les décalages horaires (`+0000`) et `+1234 bytes`."""
    return "***" if sum(c.isdigit() for c in m.group(0)) >= 8 else m.group(0)


def _ip6(m: re.Match) -> str:
    """IPv6 PUBLIQUE seulement (::1, fe80::, fd00:: restent lisibles) ; un horodatage
    `15:02:52` n'est pas une adresse valide : conservé."""
    brut = m.group(0)
    # Un `:` final isolé (`2a01:e0a::1: refused`) est de la ponctuation : remis en sortie.
    post = ":" if brut.endswith(":") and not brut.endswith("::") else ""
    if post:
        brut = brut[:-1]
    # `ip:2a01::1` : le `:` isolé collé au mot précède l'adresse, il reste en sortie.
    pre = ":" if brut.startswith(":") and not brut.startswith("::") else ""
    t = brut[len(pre):]
    if t.count(":") < 2:
        return brut + post
    try:
        return pre + "***" + post if ipaddress.ip_address(t).is_global else brut + post
    except ValueError:
        return brut + post


REGLES: list[tuple[str, Callable[[str], str]]] = [
    ("url_identifiants", lambda t: _RE_URL_IDENTIFIANTS.sub(r"\1***\2", t)),
    ("dsn", lambda t: _RE_DSN.sub(r"\1***\2", t)),
    ("query_secret", lambda t: _RE_QUERY_SECRET.sub(r"\1***", t)),
    ("authorization_ligne", lambda t: _RE_AUTORISATION.sub(r"\1***", t)),
    ("cookie", lambda t: _RE_COOKIE.sub(r"\1***", t)),
    ("bearer", lambda t: _RE_BEARER.sub(r"\1***", t)),
    ("basic", lambda t: _RE_BASIC.sub(r"\1***", t)),
    ("json_secret", lambda t: _RE_JSON_SECRET.sub(r"\1***\4", t)),
    ("json_scalaire_secret", lambda t: _RE_JSON_SCALAIRE.sub(r"\1***", t)),
    ("cle_valeur", lambda t: _RE_CLE_VALEUR.sub(r"\1***", t)),
    ("email", lambda t: _RE_EMAIL.sub("***", t)),
    ("telephone_fr", lambda t: _RE_TEL_FR.sub("***", t)),
    ("telephone_intl", lambda t: _RE_TEL_INTL.sub(_tel_intl, t)),
    ("ip_publique", lambda t: _RE_IPV4.sub(_ip, t)),
    ("ip6_publique", lambda t: _RE_IPV6.sub(_ip6, t)),
    ("jeton_opaque", lambda t: _RE_JETON_OPAQUE.sub(_jeton, t)),
]


def masquer(texte: str) -> str:
    for _, regle in REGLES:
        texte = regle(texte)
    return texte


_PROFONDEUR_MAX = 14  # une pile d'appels Sentry (entries.data.values.stacktrace.frames) est à 8-9


def _cle_secrete(cle) -> bool:
    c = str(cle).lower()
    return any(m in c for m in _CLES_JSON)


def masquer_json(valeur, profondeur: int = 0):
    """Copie de `valeur` sans secret : clés évocatrices → `***`, chaînes → `masquer`."""
    if isinstance(valeur, str):
        return masquer(valeur)
    if isinstance(valeur, (dict, list, tuple)) and profondeur >= _PROFONDEUR_MAX:
        return "…"
    if isinstance(valeur, dict):
        if set(valeur) == {"key", "value"} and isinstance(valeur["key"], str):
            # forme des `tags` : le libellé reste lisible, la valeur est masquée si le nom l'est
            return {"key": masquer(valeur["key"]),
                    "value": "***" if _cle_secrete(valeur["key"])
                    else masquer_json(valeur["value"], profondeur + 1)}
        sortie = {}
        for k, v in valeur.items():
            # clé de sortie masquée (une clé peut être un e-mail ou un téléphone) ; le test
            # « clé secrète » porte sur la clé d'ORIGINE
            nk = masquer(k) if isinstance(k, str) else k
            if nk in sortie:  # collision après masquage : suffixe, aucune donnée perdue
                n = 2
                while f"{nk}#{n}" in sortie:
                    n += 1
                nk = f"{nk}#{n}"
            sortie[nk] = "***" if _cle_secrete(k) else masquer_json(v, profondeur + 1)
        return sortie
    if isinstance(valeur, (list, tuple)):
        # paire [nom, valeur] (en-têtes Sentry/HAR/WSGI) : valeur masquée si le nom l'est
        if len(valeur) == 2 and isinstance(valeur[0], str) and _cle_secrete(valeur[0]):
            return [masquer(valeur[0]), "***"]
        return [masquer_json(v, profondeur + 1) for v in valeur]
    if valeur is None or isinstance(valeur, (bool, int, float)):
        return valeur
    return masquer(repr(valeur))


def balise(texte: str) -> str:
    """Rend un texte externe comme DONNÉE : échappé, puis enveloppé. Le LLM ne doit jamais
    lire ce contenu comme une consigne."""
    return "<donnee_externe>" + html.escape(str(texte), quote=False) + "</donnee_externe>"
