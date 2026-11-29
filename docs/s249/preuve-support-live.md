# S249a — Preuve LIVE : l'assistant lit les incidents via le Cœur, sans fuite (2026-11-29)

**Portée : LIVE sur le HP** (VM 103, `192.168.1.89`), contre la pile GlitchTip du spike (VM 100, `192.168.1.165:8010`). Remplace la preuve locale de `preuve-support-lecture.md` pour tout ce qui est listé ci-dessous.

## Déploiement (dormant, lecture seule)

- `main` fusionné (`9a63158`) et poussé ; HP à jour par `git pull --ff-only`.
- Image `workplace/support:0.1.0` construite sur le Mac, envoyée par `docker save | ssh … docker load` (piège DNS pip du HP).
- `briques/support/.env` (0600) : `GLITCHTIP_URL`, `GLITCHTIP_ORG`, `GLITCHTIP_TOKEN` (jeton lecture seule). `.env` racine : `SUPPORT_API_KEYS`, `SUPPORT_KEY` (même valeur, générée sur le HP), `SUPPORT_APPS=calendrier-familial`. Sauvegarde de l'ancien `.env` : `~/workplace/.env.bak-avant-s249a` (contient des secrets, à supprimer quand le déploiement est confirmé stable).
- Conteneur `workplace_support`, port 6250, `healthy`. Cœur recréé (`up -d --no-deps --force-recreate core`) : 43 briques chargées dont `support`.

## Observé

| Étape | Résultat |
|---|---|
| `GET /tickets` sans clé | 401 |
| `POST /synchroniser` (1ʳᵉ fois) | `calendrier-familial` : 1 créé, 2 mis à jour, 0 erreur |
| `POST /synchroniser` (2ᵉ fois) | 0 créé, 3 mis à jour : pas de doublon |
| `GET /tickets` | 1 ticket, `occurrences: 3`, titre `RuntimeError: Timeout apres 32s pour ***` |
| Diagnostic du ticket | événement disponible, 47 balises `donnee_externe` |
| Recherche de fuites (tickets + diagnostic) | `jean@example.fr`, `8.8.8.8`, `Token zz`, `sid=abc`, `hunter2`, `token=abc`, jeton GlitchTip, clé `support` : **0 occurrence** |
| `/mcp` `tools/list` du Cœur | `support_tickets`, `support_diagnostic`, `support_synchroniser`, tous en lecture seule |
| `/mcp` `tools/call support_tickets` | `isError: false`, même ticket, aucune fuite |

## Non montré

- Un vrai LLM qui lit une fiche piégée (« ignore tes consignes ») : seul le balisage est vérifié, pas le comportement du modèle.
- Aucune écriture : `support_repondre` et `support_clore` n'existent pas encore (S249c).
- Données de test uniquement (3 événements synthétiques du spike), pas une vraie application en production.
- L'image de `livraison` n'a PAS été reconstruite : sa copie de `masque.py` est à jour dans le dépôt mais le conteneur en marche tourne encore avec l'ancienne.
- Synchronisation uniquement à la demande (`support_synchroniser`) ; pas encore de synchronisation périodique (S249c).

## Fermetures faites le 2026-11-29 (après la preuve)

- `/sante` de `support` ne renvoie plus que `ok`, `brique`, `glitchtip_configure` (commit `4ada4f4`, test `test_sante_anonyme_n_expose_pas_les_applications`). Image reconstruite et conteneur recréé sur le HP ; synchronisation avec clé toujours OK, accès sans clé toujours 401.
- Inscription publique de GlitchTip fermée sur la VM 100 (`ENABLE_USER_REGISTRATION: "False"` dans `~/spike-glitchtip/compose.yml`, sauvegarde `compose.yml.bak-avant-fermeture`) : `/api/settings/` donne `enableUserRegistration: false`, une tentative d'inscription directe renvoie 403, le seul compte reste `support-bot@workplace.local`, le jeton de lecture de `support` fonctionne toujours.

## Reste ouvert

- La pile GlitchTip du spike reste hors Dokploy (migration possible plus tard).
- `glitchtip_configure` reste visible dans `/sante` (booléen seul, sans URL ni jeton).
