# S251 — Jumeaux numériques : l'assistant vérifie la faisabilité, puis les construit

Statut : **S251a CODÉ + PROUVÉ en local** (2026-11-30, branche `s251a-donnees-ouvertes`, NON mergée, NON déployée) ; S251b, S252, S253 spécifiés, rien de codé. Usage **personnel** (décision de l'utilisateur) : la licence non commerciale de Gaussian Splatting est donc acceptable, moteur derrière une interface remplaçable.
Origine : carte d'intentions « Kompa » (`~/Downloads/kompa-map.json`) comme modèle d'organisation par intention ; dépôts examinés : God's Eye View (MIT), Capacitor (MIT), Gaussian Splatting (licence Inria non commerciale), OmniVoice (Apache-2.0, hors sujet ici).

## But
Deux demandes, dans cet ordre :
1. Dire à l'assistant « est-ce possible de faire le jumeau de Toulouse / de ce musée ? » : il **interroge les bases ouvertes** et répond oui / non / partiel, chiffres et licence à l'appui.
2. Lui dire « fais-le » : il construit le jumeau.
Deux familles de jumeaux, deux méthodes (ne pas les confondre) :
- **Lieu ou objet capturé en vidéo** → Gaussian Splatting (photoréaliste, statique, visuel seulement).
- **Ville à partir de données libres** → reconstruction **géométrique** (LiDAR + emprises), pas un splat : les données ouvertes sont des vues de dessus, un splat exige des photos sous tous les angles.

## Constats vérifiés (2026-11-30)
- IGN **LiDAR HD**, Licence Ouverte 2.0 (`lov2`), fichier CSV par commune sur data.gouv.fr (version du 2026-09-07). **Toulouse (31555) : couverture 100 %**, 159 dalles, vols 2022-05-29 → 2023-09-16, ~28,5 points/m², classification IGN V5 automatique, âge 4,2 ans. Blagnac, Colomiers, Balma, Tournefeuille, Ramonville : 100 % aussi.
- Aucune maquette 3D de bâtiments de Toulouse Métropole en accès libre trouvée : l'appel d'offres 2025 la prévoit, données sources réservées au marché. **Ne pas la supposer ouverte.**
- Musée Saint-Raymond : scans d'œuvres annoncés en CC BY-SA (Sketchfab / MyMiniFactory) ; **non revérifié** qu'ils sont toujours en ligne. Augustins : inventaire et prêts, pas de scan trouvé. Abattoirs : rien.
- Capacités actuelles de l'assistant : `recherche_web` / `page_lire` ne lisent pas un CSV de 5 Mo ; `ingestion_ingerer_url` ingère un document, ne l'interroge pas ; `geo_*` ne parle pas aux bases ouvertes. **Il manque la capacité de vérification.**
- Gaussian Splatting officiel : GPU NVIDIA (CUDA, ≥ 7.0), 24 Go de VRAM pour la qualité de l'article. Le HP n'a pas de GPU NVIDIA à notre connaissance (non confirmé : labo injoignable depuis le 2026-11-28).

## Décisions proposées (à valider avant de coder)
1. **Tranche 1 dans `geo`**, comme un nouveau fournisseur (même contrat que `fournisseurs.py` : normalisé, source étiquetée, mock honnête d'abord, jamais de fausse réponse).
2. Brique **`jumeaux`** distincte (catalogue + fichiers), `calcul` reste l'exécuteur des tâches lourdes. Stockage des gros fichiers : SeaweedFS.
3. Moteur de splat **derrière une interface** (`reconstruire(video) → fichier`) pour passer à une alternative permissive (gsplat, Apache-2.0 à vérifier) sans toucher au reste si l'usage devient commercial.
4. Toute tâche longue ou payante (GPU loué) passe par l'**approbation S245** ; l'assistant annonce coût et durée avant.
5. Licences consignées avec chaque jumeau (source, licence, attribution) : ODbL OSM = attribution + partage à l'identique ; CC BY-SA des scans = partage à l'identique.

## Tranches
### S251a — « C'est possible ? » (capacité de vérification, petit) — FAIT
- Capacité `donnees_ouvertes_verifier` : entrée = lieu (commune, code INSEE ou zone) + type de jumeau ; sortie = **verdict oui / partiel / non**, chiffres (couverture, densité, âge, dates), licence, source (URL data.gouv.fr), limites (« pas de façades »), et ce qui n'a **pas pu être vérifié**.
- Source 1 : LiDAR HD par commune (CSV data.gouv.fr, mis en cache, date d'extraction affichée). Sources suivantes branchables : emprises de bâtiments (OSM / BD TOPO), musées (data.gouv.fr « musées », ODbL).
- Verdict calculé par règles explicites (ex. couverture ≥ 95 % et densité ≥ 10 pts/m² → « oui, jumeau géométrique » ; couverture partielle → « partiel » avec les dalles manquantes ; absence → « non »), jamais inventé par le LLM.
- **Résultat (2026-11-30)** : `briques/geo/donnees_ouvertes.py` + route `GET /donnees-ouvertes/verifier` + capacité `donnees_ouvertes_verifier` (geo 0.6.0) ; seuils par défaut 95 % / 10 pts/m² (env `GEO_OUVERT_*`). 14 tests hors ligne ; filet `scripts/tests_briques.sh geo` : 134 verts ; smoke manifestes vert. Essai RÉEL (Docker, vraie base data.gouv.fr) : Toulouse et 31555 → oui (100 %, 28,5 pts/m²) ; Saint-Martin → ambigu ; Atlantide → non_verifiable ; Toulouse + type « objet » → non_verifiable. **Non prouvé** : l'appel depuis l'assistant lui-même (capacité vue par le Cœur) et le déploiement HP (labo injoignable). Seuils non encore validés par l'utilisateur.
- Preuve visée : question « Toulouse ? » → **oui**, avec les chiffres ci-dessus ; commune sans dalle → **non** ; réseau coupé → réponse honnête « non vérifiable » (pas de verdict).

### S251b — Jumeau géométrique d'une zone (LiDAR + emprises)
- Entrée : zone (quartier, rectangle) ; l'assistant vérifie d'abord via S251a, puis annonce taille de téléchargement (dalles IGN) et durée, **approbation**.
- Traitement (tâche `calcul`, CPU suffisant) : télécharger les dalles, extraire sol / bâtiments / végétation, produire un modèle de terrain et des volumes de bâtiments (toits, hauteurs), format ouvert et léger pour un viewer web.
- Capacités : `jumeau_ville_creer`, `jumeaux_lister`, `jumeau_lire`, `jumeau_supprimer`.
- Affichage : viewer web de la brique ; piste God's Eye View pour le globe et les flux vivants (décision séparée après test du serveur MCP hors Docker).
- Preuve : un quartier de Toulouse (zone petite, choisie avec l'utilisateur) rendu et comparé à la réalité par l'utilisateur.

### S252 — Jumeau d'un objet puis d'une pièce par vidéo (Gaussian Splatting)
- Prérequis bloquant : **un nœud GPU NVIDIA** (machine à soi, ou GPU loué à l'heure avec plafond de coût). À trancher avant de coder.
- Chaîne : vidéo → extraction d'images → calibration (COLMAP) → entraînement → fichier de splat → viewer web. Objet d'abord (fond maîtrisé, calcul court), pièce ensuite.
- **Contrôle de qualité de la vidéo en amont** (flou, trop peu de recouvrement, reflets) avec message clair : c'est ce qui décide de la fiabilité. Guide de prise de vue donné par l'assistant.
- Entrée possible depuis la coque mobile Capacitor (S250) : caméra / partage de vidéo, envoi vers `jumeaux`.
- Preuve : un objet réel filmé par l'utilisateur, jumeau consultable, temps et coût mesurés.

### S253 (optionnel) — Musée
Seulement après S251a : vérifier quels musées publient quoi (Saint-Raymond d'abord), importer les scans d'objets libres avec attribution ; l'intérieur des salles exige une capture sur place avec accord du musée.

## Risques
- Qualité des données : LiDAR de 2022-2023, classification automatique (erreurs possibles sur toits, végétation) ; pas de façades ni textures.
- GPU absent = S252 bloqué ; coût d'un GPU loué à surveiller.
- Droits : œuvres et bâtiments peuvent être protégés même si une photo est libre ; accord du musée pour toute capture intérieure ; ne **pas** extraire les tuiles 3D photoréalistes de Google (conditions d'utilisation).
- Dépôts tiers : God's Eye View a ses propres contraintes de sécurité (SECURITY.md) et des données non commerciales (câbles sous-marins, TeleGeography) ; Node 24+ requis.
- Écart entre statut `a_tester` de beaucoup de briques et leur preuve réelle : ne pas annoncer « l'assistant sait faire » sans preuve bout en bout.

## Hors périmètre
Jumeaux de personnes (avatars) ; usage commercial ; textures photoréalistes d'une ville entière ; temps réel / capteurs IoT ; publication.

## À décider avec l'utilisateur
1. Quel quartier de Toulouse pour la preuve S251b ?
2. GPU pour S252 : machine NVIDIA disponible, GPU loué, ou portage Mac ?
3. Valider les règles de verdict de S251a (seuils).
