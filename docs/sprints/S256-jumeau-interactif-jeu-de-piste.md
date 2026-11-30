# S251c / S256+ — Jumeau réaliste, interactif, et jeu de piste sur le vrai terrain

Écrit le 2026-11-30. Demande de l'utilisateur : un jumeau qui ressemble le plus possible à la vraie ville, dans lequel on puisse **interagir**, jusqu'à un **jeu connecté** (téléphones sur le vrai terrain, positions reflétées dans le jumeau ; jeux de piste). Usage personnel.

## Fait : S251c — photo aérienne (prouvé en local)
- `ville.fetch_orthophoto` : couche IGN `ORTHOIMAGERY.ORTHOPHOTOS` (WMS `data.geopf.fr`, **sans clé**, vérifié : JPEG réel du Capitole). Texture plaquée vue de dessus sur terrain, toits et végétation ; murs colorés d'après la couleur du toit photographié (inférence, dite dans les limites). Repli sans photo si le service échoue.
- 9 tests ajoutés (61 au filet `jumeaux`). Preuve : `docs/s251/capitole-photo.png` (636 bâtiments, GLB 9,4 Mo).
- Limites : toits toujours plats ; pas de façades ; végétation en cubes ; photo d'une autre date que le LiDAR ; la licence exacte de la couche ortho n'est pas relue sur le site de l'IGN (les services RGE sont annoncés en Licence Ouverte, mais la couche « mixte » est réservée aux acteurs publics : on n'utilise pas celle-là).

## Pistes de réalisme, par gain/coût
1. **Toits en pente** : remplacer le toit plat par un maillage tiré du MNS (grille 1 m) dans l'emprise. Données déjà récupérées ; coût moyen ; gros gain visuel.
2. **Façades** : pas de source libre simple. Options à tester : attributs BD TOPO (`materiaux_des_murs`, codes à vérifier), balises OSM (`building:colour`, `building:material`), couleurs inférées. Photos de rue (Mapillary) = clé d'API et licence CC BY-SA, non évalué.
3. **Mobilier et arbres** : arbres d'alignement et mobilier urbain via données ouvertes de Toulouse Métropole et OSM (non vérifié ici : à chercher). Arbres en modèles simples au lieu de cubes.
4. **Ombres, ciel, heure du jour** (three.js) : coût faible.
5. **Grande échelle** : au-delà de ~500 m il faut du chargement par tuiles (3D Tiles). Candidats : iTowns (IGN, CeCILL-B/MIT) ou MapLibre (BSD-3) + three.js. Non évalués en profondeur.
6. Aucune maquette 3D photomaillée de Toulouse en accès libre n'a été trouvée (cf. S251) ; le photomaillage réel passerait par S252 (capture + GPU loué), pour de petites zones.

## Interaction (S256)
- Cliquer un bâtiment → fiche (usage, hauteur, étages, date, identifiant BD TOPO ; ces champs sont déjà dans les fiches) ; recherche d'un lieu ; points d'intérêt posés sur le jumeau (nom, position, texte).
- Données : une table de **points** liée au jumeau (coordonnées locales + lat/lon), CRUD par API et par l'assistant (capacités d'action avec approbation S245).

## Jeu de piste connecté (S257, S258)
- **Position réelle → jumeau** : le jumeau connaît son centre (lat/lon + Lambert-93) ; un téléphone envoie sa position, convertie en mètres locaux (même projection que la construction). La coque Capacitor (S255) donne la géolocalisation (à déclarer : `NSLocationWhenInUseUsageDescription` iOS, `ACCESS_FINE_LOCATION` Android).
- **Jeu de piste** : parcours = liste d'étapes (point, rayon, indice/énigme, réponse ou simple arrivée). Validation **côté serveur** (distance au point + horodatage) ; scores, équipes.
- **Temps réel** : WebSocket (positions des joueurs, étapes franchies) ; vue carte 3D pour l'organisateur. Réutiliser le serveur de Game Studio est possible mais ce projet se déclare indépendant : décision à prendre.
- Références vues (licences à vérifier avant tout emprunt) : HikeMap (RPG géolocalisé, MapLibre + WebSocket, licence inconnue), mapTreasureHunt (MIT, Google Maps), article Rallye (jeux géolocalisés patrimoniaux).
- **Risques** : GPS imprécis en ville dense (5 à 15 m, pire entre immeubles) → rayons d'étape larges ; géolocalisation de vraies personnes = données personnelles : consentement explicite, rien stocké au-delà de la partie, usage entre proches ; batterie ; triche par fausse position (acceptable en usage perso).

## Décisions à valider
1. Quelle zone pour le premier jeu (rayon 250 m du Capitole, ou un quartier à toi) ?
2. Serveur temps réel : dans `jumeaux`, ou Game Studio ?
3. Qui joue (toi seul, famille, amis) → décide l'authentification.
