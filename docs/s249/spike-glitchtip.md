# S249a — Spike GlitchTip sur la VM 100 (2026-11-27)

**Verdict : GO.** GlitchTip + sa base pèsent ~271 Mo en mémoire pour le seuil validé de ~700 Mo, et la VM garde ~3,6 Go disponibles (seuil : 1,5 Go).

## Version épinglée

- `glitchtip/glitchtip:6.2.6` (publiée 2026-08-08 ; la 7.0.0 date du 2026-11-09, jugée trop récente). Tag lu sur Docker Hub le 2026-11-27. Jamais `:latest`.
- `postgres:18` avec `-c max_locks_per_transaction=512` (exigé par les tables partitionnées de GlitchTip, cf. `compose.sample.yml` officiel).
- Variante **tout-en-un** (`SERVER_ROLE: all_in_one`), **sans Valkey/Redis** (`VALKEY_URL: ""` : Postgres sert de file de tâches, cache et sessions). Désactivés : `GLITCHTIP_ENABLE_LOGS`, `GLITCHTIP_ENABLE_UPTIME`, `ENABLE_ADMIN`, `GLITCHTIP_ENABLE_MCP`, `GLITCHTIP_ENABLE_DUCKDB`. Doc officielle : 256 Mo minimum en tout-en-un.

## Mesures (VM 100, 5,6 Go)

| Moment | GlitchTip (web) | Postgres | Total | `free -m` disponible |
|---|---|---|---|---|
| Avant (état de référence) | — | — | — | 3 947 Mo (1 668 Mo utilisés) |
| Après 3 événements, ~3 min | 183,6 Mo | 87,7 Mo | **271 Mo** | 3 647 Mo |
| Au repos, 11 min après la dernière requête (21:01) | 184,1 Mo | 87,7 Mo | **271,8 Mo** | 3 657 Mo |

Disque : 49 Go libres sur 59 Go. Images : GlitchTip ~250 Mo compressé.

## Mise en œuvre du spike (à reproduire pour la vraie installation)

Pile jetable lancée **hors Dokploy** dans `~/spike-glitchtip/` sur la VM (compose épinglé, port publié 8010, `SECRET_KEY` générée sur place). La création Dokploy du service définitif (projet `glitchtip`) reste à faire avec la clé owner, puis `user.assignPermissions` pour la clé de `livraison` si besoin ; ce n'est pas nécessaire à `support`, qui parle directement à GlitchTip.

Organisation, utilisateur, équipe, projet et jeton ont été créés par `manage.py shell` dans le conteneur (l'inscription étant à `ENABLE_USER_REGISTRATION=True` seulement pour le spike). **Jeton API en lecture** (portées `project:read`, `event:read`, `org:read`, `team:read`) conservé dans `~/.workplace-secrets/s249-glitchtip-token.txt` (0600), jamais dans le dépôt.

## Constats qui changent le code (à répercuter dans les tâches 3 et 5)

1. **GlitchTip ne regroupe PAS « Timeout après 30s / 31s / 32s ».** Trois événements au même point de code mais à message différent ont donné **3 issues distinctes** (ids 1, 2, 3). Le regroupement par empreinte normalisée (nombres → `N`) de notre brique `support` (tâche 2) est donc nécessaire, pas redondant.
2. **`userCount` reste à 0** alors que les événements portaient `user.id` (deux valeurs distinctes) : la colonne « utilisateurs touchés » ne peut pas se fier à ce champ. À traiter en S249b (compter via les signalements) ou en calculant depuis les événements ; en S249a on stocke la valeur renvoyée sans en tirer de conclusion.
3. **Casse des champs** : la clé de projet renvoie `projectID` (pas `projectId`) ; `count` est une **chaîne** (`"1"`) ; `culprit` de la liste d'issues est **vide** alors que le dernier événement porte `culprit: "agenda.py in charger"`. Le client doit lire le `culprit` de l'événement quand celui de l'issue est vide.
4. **Dernier événement** : `GET /api/0/issues/{id}/events/latest/` renvoie `eventID`, `groupID`, `title`, `message`, `culprit`, `entries` (types `exception` et `request` ; la requête, avec `cookies`, `data`, `env`, vit dans `entries`, pas à la racine), `tags` (liste de `{key, value}` dont `user.email`), `user` (`id`, `email`, `ip_address` **en clair**), `contexts` (**peut valoir `null`**). Tout cela doit passer par `masquer_json` ; `contexts: null` est géré (scalaire).
5. **Effet de bord du filtre de clés de `masquer_json`** : dans `tags`, la clé JSON s'appelle `key` → le NOM du tag est remplacé par `***` (la valeur est masquée à part). On perd l'étiquette des tags ; à garder en tête pour le diagnostic.
6. **Codes de l'API** : sans jeton → 401 ; issue inconnue → 404 ; **projet inconnu → 200** avec liste vide (le client ne doit pas en déduire que l'app existe).
7. **Ingestion** : l'enveloppe Sentry passe (`POST /api/{projectID}/envelope/`, en-tête `X-Sentry-Auth: Sentry sentry_version=7, sentry_key=<clé publique>`). L'e-mail, l'IP et les en-têtes `Authorization`/`Cookie` envoyés dans l'événement de test sont bien stockés **en clair** côté GlitchTip : le masquage à la lecture (côté serveur) est donc indispensable, en plus du `before_send` des SDK (S249b).

## Réponses réelles (données de test synthétiques)

Liste d'issues (extrait, `GET /api/0/projects/workplace/calendrier-familial/issues/`) :

```json
{"id": "3", "count": "1", "type": "error", "level": "error", "status": "unresolved",
 "metadata": {"type": "RuntimeError", "value": "Timeout apres 32s pour jean@example.fr",
              "filename": "agenda.py", "function": "charger"},
 "project": {"id": "1", "platform": null, "slug": "calendrier-familial", "name": "calendrier-familial"},
 "shortId": "CALENDRIER-FAMILIAL-3", "userCount": 0,
 "firstSeen": "2026-11-27T20:50:34.709Z", "lastSeen": "2026-11-27T20:50:34.709Z",
 "title": "RuntimeError: Timeout apres 32s pour jean@example.fr", "culprit": ""}
```

Clés du dernier événement : `context, contexts, culprit, dateCreated, dateReceived, dist, entries, errors, eventID, groupID, id, message, metadata, nextEventID, packages, platform, previousEventID, projectID, sdk, tags, title, type, user, userReport` ; `entries[].type ∈ {exception, request}`.

## État laissé sur la VM 100

Pile `spike-glitchtip` toujours en marche (port 8010, LAN) : organisation `workplace`, projet `calendrier-familial`, 3 issues de test. À migrer vers un projet Dokploy `glitchtip` avant la mise en service (inscription publique à désactiver), ou à supprimer (`cd ~/spike-glitchtip && sudo docker compose down -v`).
