# S257 — « Montre-moi une ville » : promenade, toits en pente, jeu de piste

Statut (2026-12-01) : **tranche 1 FAITE + prouvée LIVE HP** (capacité `jumeau_montrer`, brique 0.3.0 : vraie conversation Cœur de prod → approbation Telegram → jumeau + lien vue rue) ; **tranche 2 FAITE** (toits en pente, brique 0.4.0) ; tranche 3 (jeu de piste) à faire. Rappel piège : un appel `/assistant/chat` sans `utilisateur` n'atteint aucun approbateur Telegram (perdu en silence). Part de S251c/d (photo aérienne + vues de rue Panoramax, déjà codées et prouvées en local, branche `s251a-donnees-ouvertes`). Contexte et recherches : `S256-jumeau-interactif-jeu-de-piste.md`.

## Les trois tranches

### 1. Outil « montre-moi X » de bout en bout
- Une phrase à l'assistant (« montre-moi Toulouse ») doit créer le jumeau, attendre la fin de la construction, puis rendre le lien d'ouverture directement en vue rue.
- Aujourd'hui : `jumeau_ville_creer` → relire avec `jumeau_lire` → `jumeau_vues_de_rue`, sans enchaînement garanti.
- À faire : capacité (ou procédure du Cœur) qui enchaîne, annonce durée et limites (≈ 500 m, vues de rue seulement là où elles existent), donne le lien `?id=…&mode=rue`, et ouvre sur la vue la plus proche du lieu demandé. Zone sans couverture : le dire.
- **Preuve exigée** : une vraie conversation avec le Cœur et un modèle branché (jamais prouvée jusqu'ici), pas seulement le contrat du manifeste.

### 2. Toits en pente — FAIT (0.4.0)
Réalisé : chaque emprise est triangulée (earcut) puis subdivisée (≤ 3 m, k ≤ 3, budget 600 triangles/bâtiment et 120 000 pour la scène) ; hauteur des sommets = MNS interpolé au mètre, prolongé depuis l'intérieur de l'emprise (érosion 1 px) pour ne pas mélanger sol voisin ; murs subdivisés pour suivre la ligne de toit (pignons). Repli toit plat si hauteur non-LiDAR, > 30 % de trous MNS, ou relief < 0,8 m. Mesuré sur le Capitole : 543/646 toits en pente (84 %), construction ≈ 10-14 s, GLB ≈ 25 Mo (88 Mo / 75 s sans budget). Les jumeaux déjà construits restent plats (non reconstruits ; `jumeau_montrer` reprend l'existant).
Spec d'origine :
- Remplacer le toit plat par un maillage tiré du MNS (grille 1 m) dans l'emprise du bâtiment, texturé par la photo aérienne. Données déjà récupérées.
- Mesure : comparer à la photo (formes de toits) ; garder le repli toit plat si le MNS est trouble.

### 3. Jeu de piste connecté
- Position GPS du téléphone (coque Capacitor S255 : à déclarer `NSLocationWhenInUseUsageDescription` / `ACCESS_FINE_LOCATION`) convertie en mètres locaux du jumeau, affichée sur le jumeau.
- Étapes (point, rayon large car GPS urbain à 5-15 m, indice ou énigme), validation côté serveur, équipes, temps réel (WebSocket).
- Vie privée : positions de vraies personnes → consentement, rien conservé après la partie, usage entre proches.
- Décisions du 2026-12-01 : **zone = Toulouse** (Capitole d'abord) ; **Game Studio sera ajouté comme brique de la solution** (pont ; on ne modifie pas son dépôt, son REPRENDRE.md l'interdit depuis ce projet) ; **joueurs : pas encore choisis** → pas d'authentification à concevoir, partie ouverte par code court, à durcir quand on saura qui joue.
- Constat (lecture de Game-Studio/REPRENDRE.md) : Game Studio est un moteur de monde multijoueur 3D/tuiles (serveur 6240, client Godot, protocole 10) ; il n'a pas de notion de position GPS réelle ni de jeu de piste. Le brancher comme serveur temps réel du jeu de piste exige un pont + un client qui lui parle ; à cadrer avant de promettre que le jeu de piste passe par lui.

## Caméras en direct (note)
Aucune source ouverte trouvée pour Toulouse. Pistes licites : Windy Webcams (clé + conditions à relire), flux YouTube intégrés, caméras de l'utilisateur. Jamais de caméras privées non protégées.

## Dépendances et ordre conseillé
1 (court, rend la demande utilisable) → 2 (réalisme) → 3 (le plus gros ; dépend du téléphone/coque, dont le lancement simulateur n'est pas prouvé).
