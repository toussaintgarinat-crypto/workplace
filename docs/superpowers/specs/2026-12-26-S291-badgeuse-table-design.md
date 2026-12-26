# S291 — Brique badgeuse, premier usage : la table

## Intention
Savoir **qui est là** avec un profil réutilisable (prénom ou surnom). Au restaurant : qui doit quoi à la
même table, et fidéliser. Plus tard : soirées à thème entre tables, puis ouverture d'une gâche
électrique chez un particulier.

## Approches étudiées
- **A. Le téléphone lit un QR fixé sur le lieu** (choisie) : aucun lecteur, le QR seul ne donne aucun
  droit, le geste au restaurant ne change presque pas.
- **B. La personne montre son QR à un lecteur** : caméra à chaque point, une capture d'écran le copie.
- **C. Carte sans contact** : lecteur à chaque point, cartes bon marché clonables. Ajoutable plus tard.

## Brique `badgeuse` (nouvelle)
Elle ne connaît que l'identité et les passages, jamais les commandes ni les points.
- **Profil** : prénom ou surnom, e-mail vérifié par un code à 6 chiffres (envoyé par la brique mail).
- **Badge** : après vérification, le téléphone reçoit un jeton longue durée, révocable.
- **Lieu** : déclaré par une application cliente (ici : un restaurant). Une application ne voit que les
  passages de ses propres lieux.
- **Passage** : profil, lieu, repère (la table), heure. Effacés après 12 mois.
- **Droits de la personne** : voir et effacer son profil et ses passages.
- Accès serveur à serveur avec clé d'API. Le téléphone ne parle qu'au restaurant, qui relaie :
  une seule adresse à ouvrir au public.

## Au restaurant
- À l'arrivée sur la page de la table : « J'ai un badge / en créer un », ou continuer avec un prénom
  tapé comme aujourd'hui. **Le badge n'est jamais obligatoire pour commander.**
- Téléphone déjà reconnu : le surnom est rempli et le passage enregistré, sans rien taper.
- Deux mêmes surnoms à une table : suffixe (« Sam 2 »).
- Plusieurs convives sur un appareil : le badge ne représente que son propriétaire, les autres restent
  des prénoms tapés.
- **Qui doit quoi** : le détail d'une table (salle) liste chaque convive avec commandé, payé, reste.
  Réutilise le partage par convive existant.
- **Fidélité** : si le programme est actif et que la personne l'accepte pour ce restaurant (un accord
  par restaurant), son e-mail vérifié crée ou retrouve son compte fidélité sans second code. Les règles
  de points ne changent pas (paiement par carte confirmé seulement).
- Badgeuse éteinte ou injoignable : la page de table marche comme aujourd'hui.

## Hors périmètre
Soirées à thème, porte et gâche (qui exigeront en plus empreinte ou visage via *passkey*), carte sans
contact, contrôle de sortie, migration des comptes fidélité existants.

## Contraintes
- Les clients hors Wi-Fi n'atteignent rien tant que les pages client ne sont pas ouvertes au public
  (décision distincte, en attente).
- RGPD : consentement horodaté, aucun partage d'un restaurant à l'autre.

## Laissé au réalisateur
Port libre, schéma SQLite, textes FR/EN, mise en forme. Même pile que la brique restaurant
(FastAPI, SQLite, page HTML sans framework).

## Réussite
Sur deux téléphones à la même table : l'un badge, l'autre tape un prénom ; les deux commandent ; la
salle montre qui doit quoi. À la visite suivante le premier est reconnu sans rien taper, et ses points
suivent après un paiement par carte.
