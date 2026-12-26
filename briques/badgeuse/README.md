# Badgeuse

Qui est là : profil (prénom ou surnom, e-mail vérifié par code), badge (le téléphone reconnu),
passages. Appels de serveur à serveur avec `X-API-Key` ; le téléphone ne lui parle jamais.

Réglages (`.env` racine) : `BADGEUSE_KEYS="restaurant:<clé>,nami:<clé>"`, `BADGEUSE_SECRET`,
`MAIL_URL`, `MAIL_KEY`. Chaque application ne voit que ses passages ; effacés après 365 jours.

Tests : `python3.11 -m pytest -q`
