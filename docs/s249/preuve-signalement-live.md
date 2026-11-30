# S249b — preuve LIVE (2026-11-30, HP 192.168.1.89)
Image workplace/support:0.2.0 (build Mac, docker save|load), `SUPPORT_SIGNAL_KEYS` ajoutée au .env racine du HP (clé dans ~/.workplace-secrets/s249b-signal-key.txt sur le Mac). CORS_ORIGINS inchangé (aucune app n'embarque encore le snippet).
- POST /signaler : bon cas 201 ; mauvaise clé 403 ; sans consentement 422.
- 2 signalements (u1, u2) → 1 ticket, 2 occurrences, 2 utilisateurs ; ticket GlitchTip distinct intact.
- Diagnostic : « jean@x.fr » et « abcdef123456 » (jeton d'URL) absents ; texte d'injection présent mais balisé <donnee_externe>, aucune action déclenchée.
- GET /signaler.js servi.
Reste : ajouter l'origine de l'app à CORS_ORIGINS en l'intégrant ; S249c.
