# S257 — « Montre-moi une ville » : promenade, toits en pente, jeu de piste

Statut (2026-12-01) : **tranche 1 FAITE + prouvée LIVE HP** (capacité `jumeau_montrer`, brique 0.3.0 : vraie conversation Cœur de prod → approbation Telegram → jumeau + lien vue rue) ; **tranche 2 FAITE** (toits en pente, brique 0.4.0) ; **tranche 3a FAITE** (jeu de piste GPS, brique 0.5.0, prouvé sur uvicorn réel ; pas encore essayé dehors avec un vrai téléphone) ; **3b FAITE** (brique `game-studio` 0.1.0, pont lecture seule, port 6270, prouvée contre le vrai Game Studio du Mac ; NON déployée sur le HP car Game Studio tourne sur le Mac) ; joueurs visibles dans la scène 3D (jumeaux 0.5.1). Rappel piège : un appel `/assistant/chat` sans `utilisateur` n'atteint aucun approbateur Telegram (perdu en silence). Part de S251c/d (photo aérienne + vues de rue Panoramax, déjà codées et prouvées en local, branche `s251a-donnees-ouvertes`). Contexte et recherches : `S256-jumeau-interactif-jeu-de-piste.md`.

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

### 3a. Réalisé (0.5.0) — `piste.py` + `/piste*` + `jouer.html`
- `POST /piste` (capacité `jumeau_jeu_de_piste_creer`, gardée) → code de 5 caractères + lien `/jouer?code=…` ; parcours `modele:"capitole"` (Capitole → place Wilson → Saint-Sernin, coordonnées à vérifier sur le terrain) ou parcours libre (1-30 étapes, rayon 15-200 m).
- Joueurs : `POST /piste/{code}/rejoindre` (nom, équipe, **consentement obligatoire**) → jeton ; WebSocket `/piste/{code}/ws` (repli HTTP `/position`). Progression par équipe.
- Triche/sécurité : coordonnées d'étape jamais envoyées au client (indice seul) ; validation serveur (distance ≤ rayon + précision déclarée plafonnée à 25 m) ; déplacement > 12 m/s rejeté ; jeton par joueur ; indication « chaud/froid » sans direction.
- Vie privée : positions en mémoire seulement, effacées à `terminer` ou après 6 h d'inactivité ; aucune écriture disque.
- Limites : état en mémoire (perdu au redémarrage de la brique), un seul processus, pas de compte (joueurs non choisis), pas d'affichage des joueurs dans la scène 3D (le serveur fournit déjà x/z si `jumeau_id`), page de jeu non testée sur vrai GPS ni dans la coque Capacitor (permissions iOS/Android à déclarer).
- Joueurs sur le jumeau (0.5.1) : `POST /piste` avec `jumeau_id` renvoie aussi `lien_suivi` (`/?id=…&suivre=CODE`) ; la page 3D interroge `/piste/{code}` toutes les 3 s et dessine une bille + étiquette (couleur par équipe) à la position en mètres. Le code de partie sert de secret : qui le connaît voit les positions.
- 3b : brique `game-studio` (pont **lecture seule**, ne modifie pas son dépôt) : `game_studio_statut`, `game_studio_mondes_lister`, `game_studio_monde_valider`. Piège : Game Studio refuse les en-têtes Host non locaux (« Invalid host header ») → le pont envoie `Host: 127.0.0.1:6240`. Le jeu de piste ne passe PAS par Game Studio (pas de notion GPS) ; créer des mondes / lancer son serveur en ligne = extension à décider avec garde d'approbation. Pour le déployer sur le HP il faudrait y faire tourner Game Studio (ou un tunnel) : non fait.

## Caméras en direct (note)
Aucune source ouverte trouvée pour Toulouse. Pistes licites : Windy Webcams (clé + conditions à relire), flux YouTube intégrés, caméras de l'utilisateur. Jamais de caméras privées non protégées.

## Dépendances et ordre conseillé
1 (court, rend la demande utilisable) → 2 (réalisme) → 3 (le plus gros ; dépend du téléphone/coque, dont le lancement simulateur n'est pas prouvé).
