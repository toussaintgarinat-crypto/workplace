# Brancher le signalement « support » dans une app (S249b/c)
1. `.env` racine du HP : `SUPPORT_APPS` contient l'app ; `SUPPORT_SIGNAL_KEYS="app:clepublique,…"` (`openssl rand -hex 16`) ; ajouter l'ORIGINE exacte de l'app (schéma+hôte+port) à `CORS_ORIGINS` (valeur partagée par ~45 briques : ajouter, ne pas remplacer). Recréer la brique : `cd briques/support && docker compose up -d`.
2. Dans la page de l'app : `<script src="http://HP:6250/signaler.js" data-app="app" data-cle="clepublique" data-user="ID_OPAQUE" data-version="X.Y.Z" defer></script>`. `data-user` = identifiant opaque (jamais e-mail ni nom) : sans lui, pas de réponse du support.
3. SDK d'erreurs (Sentry/GlitchTip) : `beforeSend: WorkplaceSupport.beforeSend`.
4. Vérifier : un signalement de test, `support_tickets`, puis supprimer le ticket de test.
La clé publique n'est pas un secret : elle borne l'app, la limite de débit protège (5/10 min par IP+app, 60/h par app).
