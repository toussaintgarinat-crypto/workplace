# S257 — « Montre-moi une ville » : promenade, toits en pente, jeu de piste

Statut : **spécifié, rien de codé** (2026-11-30). À reprendre plus tard sur demande de l'utilisateur. Part de S251c/d (photo aérienne + vues de rue Panoramax, déjà codées et prouvées en local, branche `s251a-donnees-ouvertes`). Contexte et recherches : `S256-jumeau-interactif-jeu-de-piste.md`.

## Les trois tranches

### 1. Outil « montre-moi X » de bout en bout
- Une phrase à l'assistant (« montre-moi Toulouse ») doit créer le jumeau, attendre la fin de la construction, puis rendre le lien d'ouverture directement en vue rue.
- Aujourd'hui : `jumeau_ville_creer` → relire avec `jumeau_lire` → `jumeau_vues_de_rue`, sans enchaînement garanti.
- À faire : capacité (ou procédure du Cœur) qui enchaîne, annonce durée et limites (≈ 500 m, vues de rue seulement là où elles existent), donne le lien `?id=…&mode=rue`, et ouvre sur la vue la plus proche du lieu demandé. Zone sans couverture : le dire.
- **Preuve exigée** : une vraie conversation avec le Cœur et un modèle branché (jamais prouvée jusqu'ici), pas seulement le contrat du manifeste.

### 2. Toits en pente
- Remplacer le toit plat par un maillage tiré du MNS (grille 1 m) dans l'emprise du bâtiment, texturé par la photo aérienne. Données déjà récupérées.
- Mesure : comparer à la photo (formes de toits) ; garder le repli toit plat si le MNS est trouble.

### 3. Jeu de piste connecté
- Position GPS du téléphone (coque Capacitor S255 : à déclarer `NSLocationWhenInUseUsageDescription` / `ACCESS_FINE_LOCATION`) convertie en mètres locaux du jumeau, affichée sur le jumeau.
- Étapes (point, rayon large car GPS urbain à 5-15 m, indice ou énigme), validation côté serveur, équipes, temps réel (WebSocket).
- Vie privée : positions de vraies personnes → consentement, rien conservé après la partie, usage entre proches.
- À trancher avant : zone du premier jeu ; serveur temps réel dans `jumeaux` ou réutilisation de Game Studio (projet indépendant) ; qui joue.

## Caméras en direct (note)
Aucune source ouverte trouvée pour Toulouse. Pistes licites : Windy Webcams (clé + conditions à relire), flux YouTube intégrés, caméras de l'utilisateur. Jamais de caméras privées non protégées.

## Dépendances et ordre conseillé
1 (court, rend la demande utilisable) → 2 (réalisme) → 3 (le plus gros ; dépend du téléphone/coque, dont le lancement simulateur n'est pas prouvé).
