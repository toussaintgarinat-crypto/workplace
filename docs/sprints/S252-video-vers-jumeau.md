# S252 / S255 — GPU loué (RunPod) et coque mobile de l'assistant

Statut au 2026-11-30 : branche `s251a-donnees-ouvertes`, rien poussé ni déployé.

## GPU loué (RunPod) — `briques/jumeaux/gpu_runpod.py`
- Client de location de pod (API officielle `rest.runpod.io/v1`, schéma OpenAPI vérifié) : création, lecture, destruction, attente du démarrage, `session()` qui détruit toujours le pod.
- Garde-fous : pas de clé = refus ; prix horaire au-dessus du plafond (`RUNPOD_PRIX_MAX_HEURE`, défaut 1 $/h) ou inconnu = pod détruit aussitôt ; durée maximale (`RUNPOD_DUREE_MAX_MIN`, défaut 90) ; échec de destruction = alerte explicite. 11 tests sur transport simulé, filet `jumeaux` vert.
- **Non prouvé** : aucun appel réel (pas de clé RunPod). Prix, disponibilité du GPU `RTX 4090` et délai de démarrage ne sont pas mesurés.
- **Pas encore fait** : l'image du pod (COLMAP + Gaussian Splatting Inria, licence non commerciale = usage perso), le transfert vidéo → pod → fichier, le contrôle qualité de la vidéo, et la capacité d'assistant `jumeau_objet_creer` (volontairement NON exposée tant que la chaîne ne marche pas). Toute location passera par l'approbation S245 avec coût annoncé.

## Coque mobile de l'assistant — `mobile/assistant/`
- Capacitor, charge le tableau de bord du Cœur (`APP_URL`, défaut `http://localhost:5100/dashboard`). Micro et caméra déclarés (iOS : `NSMicrophoneUsageDescription`, `NSCameraUsageDescription` ; Android : `RECORD_AUDIO`, `CAMERA`). Le tableau de bord utilise déjà `getUserMedia`.
- **Prouvé** : le Cœur local démarre (image `workplace/core`, `/dashboard` répond 200) et la coque iOS **compile** pour le simulateur (`./build.sh ios`, BUILD SUCCEEDED).
- **Non prouvé** : lancement dans le simulateur (les commandes `simctl install/launch` se sont bloquées plusieurs fois, capture noire), build Android, comportement réel du micro dans la WebView, partage entrant et notifications push (hors périmètre ici).
