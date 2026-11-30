# S249c — preuve LIVE (2026-11-30, HP)
Images `workplace/support:0.3.0` + `core-core:latest` (retour arrière `core-core:avant-s249c`). Appels sous l'identité `Toussaint` via `outils.executer` dans le Cœur.
- `support_triage` (ticket 2) : exécuté sans approbation, note visible (balisée) dans le diagnostic.
- `support_repondre` : NON exécuté, demande d'approbation 034b8c75 (reversible) envoyée sur Telegram ; après le tap de l'approbateur, la réponse est stockée (historique : `reponse`) et lue par les auteurs du signalement via `GET /reponses` (u1 et u2), pas par un autre identifiant.
- Non rejoués en LIVE : `support_clore` / `support_rouvrir` (couverts par les tests de la brique).
Reste : ticket de test #2 à purger, revue de code, CORS à l'intégration du snippet.
