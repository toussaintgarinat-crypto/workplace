# S292 — Soirées à thème entre tables

État : en attente d'approbation.

## Intention
Faire jouer les tables d'un restaurant entre elles : blind test (musique, cinéma), culture générale,
thème (années 80, sorciers…). Des manches, des équipes, un score ; seul le contenu change avec le thème.

## Buts
- Deux modes, choisis par soirée : **une réponse par table** ou **chacun joue**.
- L'IA propose le paquet de questions d'un thème ; le restaurateur relit et corrige avant la soirée.
- Le patron **ou un serveur** fait avancer le jeu et lance les extraits.

## Hors périmètre
Karaoké, rétro-jeux, droit d'entrée payant, gestion des lots, bonus de rapidité, diffusion ou stockage
de musique par l'application, réutilisation hors restaurant.

## Approches étudiées
- **A. Dans la brique restaurant** (choisie) : tables, surnoms, badge, direct (WebSocket) et adresse
  publique existent déjà ; ne sert qu'au restaurant.
- **B. Brique `soirees` séparée** : réutilisable, mais relais, déploiement et sauvegarde en plus pour un
  usage qui n'existe pas encore.
- **C. Service du marché** (Quizado…) : rien à coder, mais abonnement et aucun lien avec les tables.

## Déroulé
1. **Avant** (back-office, patron) : créer une soirée (titre, thème, mode), demander des questions à
   l'IA, les relire, corriger, supprimer, ajouter à la main.
2. **Lancement** (écran animateur, patron ou serveur). Une seule soirée en cours par restaurant.
3. **Rejoindre** : le client scanne le QR de table habituel ; la page de table affiche la soirée en
   cours. Il n'a rien à commander pour jouer, et peut continuer à commander pendant le jeu.
4. **Chaque question** : l'animateur l'ouvre (et lance l'extrait si c'est un blind test), les téléphones
   répondent, il ferme et révèle, le classement s'affiche. Rien n'avance tout seul.
5. **Fin** : classement final.

## Choix proposés (à corriger si besoin)
- Toutes les questions, blind test compris, sont à **4 choix** : correction automatique, sans litige.
  1 point par bonne réponse ; les ex æquo restent ex æquo.
- **Blind test** : chaque question porte pour l'animateur la référence du morceau à lancer (titre,
  artiste ou film). Il le joue depuis son appareil sur l'enceinte. Les joueurs ne voient jamais la référence.
- **Mode table** : n'importe quel téléphone de la table répond ; la dernière réponse avant la fermeture
  compte. Classement par surnom de table (« Table 4 » à défaut).
- **Mode individuel** : classement des joueurs sous le prénom ou surnom utilisé à la table (badge ou
  tapé), avec le numéro de table. L'écran prévient avant de rejoindre que ce nom sera visible de la salle.
  Pas de classement par table en plus.
- **Grand écran facultatif** (télé ou vidéoprojecteur) : question, choix, réponse révélée, classement.
  Tout reste jouable sans lui, les téléphones affichant la même chose.
- Le badge n'est jamais obligatoire.
- La soirée et ses scores restent consultables par le restaurateur 12 mois, puis sont effacés.

## Contraintes
- La bonne réponse ne part vers un téléphone ou le grand écran **qu'après** la révélation.
- Le score est figé à la fermeture : la clôture d'addition d'une table en cours de soirée ne l'efface pas.
- Les clients arrivent par `table.yourownpro.com` (liste blanche de chemins) : tout nouveau chemin client
  doit y être ajouté, et lui seul. Les écrans animateur et préparation exigent une connexion.
- Téléphone rechargé ou reconnecté : il retrouve la question en cours et son score.
- Gateway injoignable : le restaurateur saisit les questions à la main.
- Textes FR/EN.
- SACEM : une soirée à thème se déclare à part de la musique d'ambiance — le rappeler au restaurateur à
  la création d'un blind test. Pas de logo ni de visuel de marque (Harry Potter…).

## Laissé au réalisateur
Schéma, noms des modules et des routes, mise en forme, nombre de questions demandé à l'IA (10 par défaut),
même pile que la brique (FastAPI, SQLite, pages sans framework).

## Réussite
Deux tables, trois téléphones, une télé. En mode table puis en mode individuel : un paquet « années 80 »
proposé par l'IA et corrigé, lancé par un compte serveur, cinq questions jouées, le bon classement
partout, et aucune bonne réponse lisible dans les échanges avant la révélation.
