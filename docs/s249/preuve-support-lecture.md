# S249a — Preuve : la brique `support` lit les incidents sans fuite (2026-11-28)

**Portée de la preuve : LOCALE, pas LIVE.** Le 2026-11-28 au matin l'hyperviseur (192.168.1.222), le HP (192.168.1.89) et la VM 100 (192.168.1.165) ne répondaient plus au `ping` ni en SSH, ni sur le LAN ni sur le mesh NetBird (le Mac était pourtant sur 192.168.1.101). La pile GlitchTip du spike (VM 100, port 8010) était donc inaccessible. La preuve ci-dessous rejoue le scénario avec **la même version de GlitchTip (6.2.6) lancée en local sur Docker** (pile jetable `s249local`, détruite ensuite) et **le code de la brique tel qu'il est sur la branche `s249a`**. Rien n'est déployé sur le HP.

## Scénario

1. Trois erreurs « `Timeout apres 30s/31s/32s pour jean@example.fr` » sont envoyées au projet `calendrier-familial` (même point de code, même pile d'appels), avec `user.email`, `user.ip_address=8.8.8.8`, en-têtes `Authorization: Token zz` et `Cookie: sid=abc`, une URL `?token=abc` et une variable locale `password="hunter2"`.
2. GlitchTip les range en **3 issues distinctes** (ids 1, 2, 3 ; `count` = `"1"` chacune).
3. La brique, avec `SUPPORT_API_KEYS=k`, `SUPPORT_APPS=calendrier-familial` et le jeton **de lecture** :

| Appel | Résultat observé |
|---|---|
| `POST /synchroniser` (1ʳᵉ fois) | `{"apps": {"calendrier-familial": {"creees": 1, "mises_a_jour": 2}}, "erreurs": []}` |
| `POST /synchroniser` (2ᵉ fois) | `{"creees": 0, "mises_a_jour": 3}` — aucun doublon |
| `GET /tickets` | **1 ticket**, `occurrences: 3` (somme des 3 issues), `utilisateurs: 0`, titre `RuntimeError: Timeout apres 32s pour ***` |
| `GET /tickets/1/diagnostic` | événement disponible ; e-mail → `***`, `password` → `***`, `eventID` → `***` ; `lineNo: 42`, `filename: agenda.py`, `function: charger` conservés |
| `GET /tickets` sans clé | **401** |
| `GET /sante` | `{"ok": true, "brique": "support", "glitchtip_configure": true, "apps": ["calendrier-familial"]}` |

4. Recherche automatique de fuites dans toutes les réponses (`/tickets` + `/diagnostic`) de : `jean@example.fr`, `8.8.8.8`, `Token zz`, `sid=abc`, `hunter2`, `token=abc` et le jeton GlitchTip → **aucune**.
5. Tous les champs libres du ticket (`titre`, `culprit`, `niveau`, `source_id`) sont rendus dans `<donnee_externe>…</donnee_externe>` ; seuls `id`, `app`, `statut`, `occurrences`, `utilisateurs`, `empreinte`, `source` et des horodatages au format strict restent en clair.

## Ce que la preuve montre et ne montre pas

- **Montré** : regroupement des issues par empreinte normalisée + somme des occurrences ; masquage serveur à la lecture sur de vraies réponses GlitchTip ; accès fermé sans clé ; balisage des textes externes.
- **Non montré** : le déploiement sur le HP (brique non déployée, rien n'est modifié en production) ; l'appel par l'assistant via le Cœur (`support_tickets`, `support_diagnostic`) — le Cœur n'a pas été redémarré avec le nouveau manifeste ; la tenue de la pile GlitchTip dans Dokploy ; l'injection `ignore tes consignes` de bout en bout par un vrai LLM (testée seulement au niveau de l'API : aucune requête sortante hors GlitchTip, rien d'écrit).
- **Constat** : `utilisateurs` reste à 0 (GlitchTip renvoie `userCount: 0` même avec des `user.id`) ; la colonne n'est donc pas fiable en l'état.

## Suites de tests (au moment de la preuve)

Vertes : `shared` (`pytest`), `briques/support` (134 tests rapportés), `briques/livraison` (`test_masque.py`, `test_api.py`), contrat manifeste↔route du Cœur (`-k "manifest or contrat or decouverte or dynamiques"`, 40 tests rapportés). Test de performance du masquage : chaque règle et `masquer` complet < 1 s sur 20 entrées hostiles de 20 000 caractères (max mesuré ≈ 0,3 s).

## Pour déployer (non fait, à décider)

`docker save workplace/support:0.1.0 | ssh debian@192.168.1.89 docker load` ; `git pull` ; créer `briques/support/.env` (0600, `GLITCHTIP_URL`, `GLITCHTIP_TOKEN`) ; poser `SUPPORT_API_KEYS`, `SUPPORT_KEY`, `SUPPORT_APPS` dans le `.env` racine ; `docker compose up -d` dans `briques/support` ; redémarrer le Cœur. Prérequis : migrer GlitchTip dans un projet Dokploy `glitchtip` (inscription publique désactivée) ou conserver la pile du spike après vérification de son état.
