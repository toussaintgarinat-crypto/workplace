# Brique `verification` — double vérification réutilisable (S262, 2026-12-03)

**Demande** : que la vérification par code (e-mail, SMS) soit une brique indépendante, branchable à d'autres solutions.
**Décision** : brique maison (option 1), pas d'adoption d'`otpgateway` (knadh) : licence, entretien et SMS non vérifiés,
besoin petit. Modèle `courrier-recommande` / `signature` (FastAPI, SQLite, dry_run, clé d'API par solution).
- Port 6300 ; canaux e-mail (SMTP) + SMS (via `telephonie`) ; extensible.
- Pas de capacité d'assistant (anti-abus : spam de codes vers des tiers).
- Le code n'est jamais renvoyé par l'API (le destinataire le reçoit hors bande), stocké en HMAC, jamais journalisé.
- SMS : Telegram et le SMS reposent sur le même numéro → l'e-mail reste plus indépendant ; le SMS sert aux solutions
  clientes (validation d'un numéro, paiement…).
**À faire ensuite** : faire appeler cette brique par `core/approbations_mail.py` (S261) ; brancher un vrai fournisseur
SMS dans `telephonie` ; preuve réelle SMTP/SMS.
**Déployée** sur le HP (6300, `dry_run`, healthy, 17 tests hors-ligne) ; rien ne l'appelle encore, aucun canal configuré.
