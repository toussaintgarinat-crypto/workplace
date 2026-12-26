# Brique `restaurant` — commande & paiement à table par QR

Produit autonome (port **6010**) : un restaurateur crée un compte, gère un ou plusieurs
restaurants **totalement cloisonnés**, et ses clients commandent + paient à table en
scannant un QR code. Inspiré de Sunday / Skeat, mais souverain (rien ne sort vers un tiers).

## Les trois surfaces

| Surface | URL | Auth |
|---|---|---|
| **Back-office** restaurateur | `/` | compte (email + mot de passe) |
| **Cuisine** (plein écran) | `/cuisine?resto=<id>` | session du back-office |
| **Client** (ouvert par le QR) | `/carte/<code>` | aucune — le code de table fait *capability* |

## Le parcours

1. Le restaurateur compose sa **carte** (prix éditable, photo prise au téléphone,
   bascule *Disponible* pour les ruptures, *Plat du jour*) et crée ses **tables** → un
   **QR code** par table (généré **localement**, `segno`, jamais un service tiers).
2. Le client **scanne**, choisit son **prénom / numéro de siège**, commande. La commande
   part en **cuisine en temps réel** (WebSocket), étiquetée table + convive.
3. Au moment de payer, l'addition se règle par **répartition flexible** (v0.9.0) : **chacun
   sa part**, **partage égal** en N convives, ou **montant libre** — en ligne (paiement
   **mock honnête** en incrément 1, marqué « démo »), ou **en espèces** validées par le
   restaurateur. La tablette et les clients voient le **« reste à payer »** bouger en direct.

## Prêt pour la vente (v0.2.0)

- **Clôture de table** : « Clôturer la table » archive un **ticket** et remet la table à
  zéro → le groupe suivant repart vierge (les sessions sont cloisonnées). Refuse s'il
  reste à payer, sauf `force` (départ assumé par le resto).
- **TVA & ticket** : taux de TVA réglable par restaurant, **ventilation HT/TVA** sur
  l'addition, **ticket imprimable**.
- **Sécurité prod** : sessions **révocables** (changer le mot de passe ou « déconnecter
  tous les appareils » invalide les anciens jetons), **anti-brute-force** sur les routes
  d'auth, refus de démarrer en prod avec le secret de dev (`RESTAURANT_ENV=prod`).
- **Confort** : **catégories** de carte (Entrées/Plats/Boissons…), **pourboire** optionnel.

Restent hors-code (pas de notre ressort) : **paiement réel** (Stripe Connect Express,
incrément séparé) et **hébergement HTTPS** (Proxmox/cloud + domaine).

## Assistant carte & pilotage par le Cœur (v0.4.0)

Trois surfaces complémentaires pour **gérer la carte avec un assistant** — utile surtout à
l'**onboarding d'un nouveau restaurant**.

- **Importer une ancienne carte** (onglet du back-office) : le restaurateur **photographie /
  dépose** son ancienne carte → la brique délègue l'**OCR** à la brique [`vision`](../vision)
  puis la **structuration** (plats : nom / prix / catégorie) au LLM de la **Gateway** → propose
  une carte **éditable**. Le restaurateur corrige, puis **« Ajoute à ma carte »** (création en
  lot). Rien n'est écrit avant validation. Repli **honnête** : OCR illisible ou briques
  éteintes ⇒ proposition vide + la raison, jamais de plat inventé.
  Endpoints (session) : `POST /restaurants/{id}/carte/importer` (propose), `POST …/plats/lot`.
- **Générer une carte** : pas d'ancienne carte ? Le restaurateur **décrit son concept**
  (cuisine, ambiance, gamme de prix) → le LLM Gateway **génère une carte complète** structurée
  par sections, prix réalistes en centimes → même flux éditable → ajout. Repli honnête (vide +
  raison). Endpoint (session) : `POST /restaurants/{id}/carte/generer`.

- **Carte pilotable par l'assistant / MCP** : le manifest déclare des `capacites`
  (`restaurant_carte_lister`, `restaurant_infos`, `restaurant_plat_ajouter / _modifier /
  _supprimer`) → découvertes automatiquement par le Cœur (S63/S64) et exposées via son
  Gateway MCP (S74). Le Jarvis (voix/chat) ou un client MCP peut donc **gérer la carte**
  (« ajoute un tartare à 16,50 € au restaurant X »). Chemin de **service** `/service/...`
  authentifié par clé `RESTAURANT_KEY` (en-tête `X-API-Key`), scoppé par `restaurant_id`.
  **Fail-closed** : sans `RESTAURANT_KEY`, le chemin de service est **éteint** (503).

> Limite honnête (mono-utilisateur aujourd'hui) : qui détient `RESTAURANT_KEY` peut viser
> n'importe quel `restaurant_id` via le Cœur. Le cloisonnement reste tenu **en base** (chaque
> opération passe par le compte propriétaire dérivé du resto) ; l'**isolation par restaurateur
> côté Cœur** relève de l'épopée multi-tenant à venir.

## La soirée : surnom, tournée, souvenir & annulation (v0.11.0)

Quatre touches pour rendre le service plus humain — trois côté convives, une côté cuisine.

- **🏷️ Renommer la tablée** — les convives donnent un **surnom rigolo** à leur table
  (« Les Gloutons », « La Joyeuse Marmite »…) depuis la page **Addition**. C'est un
  **souvenir** affiché côté client (pas imprimé sur le ticket fiscal). Stocké sur la session
  courante (`tables.nom_session`), **effacé à la clôture** comme le PIN → le groupe suivant
  repart vierge. `POST /t/{code}/nommer` (nom vide = retirer), diffusé en direct à la table.
- **🍻 Je paye ma tournée** — un convive règle **tout le reste de la table** d'un clic +
  message festif. Nouveau `mode=tournee` de `domaine.montant_a_encaisser` (vise = reste global),
  donc **toujours borné** au reste réel (anti-surpaiement inchangé). Passe par le même
  `POST /t/{code}/payer`.
- **📜 Souvenir de soirée** — en fin de repas, un petit récap (surnom + plats partagés + total).
  Ton festif **délégué au LLM** via la Gateway (`souvenir.py`, modèle gratuit par défaut), avec
  **repli FACTUEL local honnête** si l'assistant est hors ligne — `genere_par` dit toujours la
  vérité (`ia` / `local`), **aucune anecdote inventée**. `GET /t/{code}/resume?lang=fr`.
- **🗑️ Annuler une commande en cuisine** — le **staff** retire une commande déjà envoyée
  (erreur de saisie, annulation client) depuis l'écran cuisine. **Retrait simple** : la commande
  sort de la file **et** de l'addition (stock **non** recrédité, pas de trace — choix produit).
  `DELETE /restaurants/{id}/commandes/{commande_id}`, **réservé au propriétaire** (404 sur le
  resto d'autrui), diffusé aux écrans cuisine et à la table.

## Stations, services & portions du jour (v0.15.0, S267)

- **Deux écrans** : `/cuisine` et `/bar` (même page, filtrée par station). Chaque plat porte une
  `station` (`cuisine` | `bar`) et un `service` (`entree` | `plat` | `dessert`), **déduits de la
  catégorie** (Boissons → bar, Desserts → dessert…) et modifiables plat par plat (back-office).
- **Une commande par station** : un panier mixte (plat + bière) crée deux commandes pour le même
  convive ; chaque écran ne voit que ses lignes et son statut « prête » est indépendant.
  L'addition reste commune. `GET /restaurants/{id}/cuisine?station=bar|cuisine`.
- **Sous-onglets Tout / Entrées / Plats / Desserts** à la cuisine, avec compteur.
- **Portions du jour** : la cuisine (ou le bar) règle le stock de chaque plat depuis son écran
  (− / + / saisie, vide = illimité) ; chaque commande le décompte en direct (mécanisme v0.6.0).

## Plan de salle depuis une vidéo (v0.20.0, S272)

- En mode « Modifier le plan » (patron), **🎥 Depuis une vidéo** : on filme la salle **vide** ; le navigateur
  extrait ~12 images (aucune vidéo n'est envoyée), le serveur (`POST /salle/analyser`, patron seul) les
  soumet à un modèle capable de lire des images via la Gateway et renvoie une **proposition**.
- La proposition s'affiche en tables fantômes (pointillés) ; le patron l'**applique** ou l'annule.
  Appliquer remplit d'abord les tables non placées, crée les manquantes, ne déplace **jamais** une
  table déjà placée. Positions **approximatives** : on ajuste ensuite au glisser-déposer.
- Modèles essayés dans l'ordre (`PLAN_VISION_MODEL`, CSV) : `free/nvidia/nemotron-3.5-super-vl`
  (mesuré : 5 tables sur 5 sur une image de test) puis `free/google/gemma-4-31b-it`. Repli
  honnête : modèle indisponible ou réponse illisible → plan vide + message, jamais de table inventée.
- Images validées (JPEG/PNG/WebP en data-URL uniquement — pas d'URL distante, 16 max, 700 Ko chacune).
  Les images quittent la brique vers le modèle : d'où la consigne de filmer sans clients ni visages.

## Stock de produits, recettes & fournisseurs (v0.19.0, S271)

- Onglet **Stock** (patron seul) : **produits** avec unité (kg, L, caisse…), stock, **seuil d'alerte**,
  lot de commande et fournisseur ; **fournisseurs** (contact, e-mail, téléphone, délai de livraison,
  jours de couverture) ; **recettes** (quantité de chaque produit pour une portion d'un plat).
- **Consommation calculée depuis les commandes** (à table, à emporter, livraison) : recette × quantité,
  tracée en mouvements. Une réservation d'emporter jamais payée **restitue** les produits.
  Le stock produit **ne décide jamais** de la disponibilité d'un plat (la cuisine garde ses portions
  du jour) ; il peut descendre sous 0, ce qui signale un écart d'inventaire. Les annulations de
  commandes à table ne recréditent pas (comme les portions). Les formats d'un plat (25 cl/50 cl)
  partagent la même recette.
- Le stock d'un produit ne se modifie que par **mouvement tracé** : réception, perte, inventaire.
- **Suggestions de commande par fournisseur** (`GET /appro/suggestions`) : déclenchées si stock ≤ seuil
  ou si le stock ne tient pas jusqu'à la livraison ; cible = seuil + consommation/jour (7 derniers
  jours) × jours de couverture, arrondie au lot supérieur. Les produits sans fournisseur sont listés à part.
- Le restaurateur **ajuste puis valide** → **bon de commande** exportable en texte (mail/SMS) ou CSV ;
  « reçue » incrémente les stocks (une seule fois), « annulée » ne touche à rien.
- Pas d'envoi automatique au fournisseur : le bon est copié/téléchargé par le restaurateur.

## Emporter & livraison (v0.18.0, S270)

- **Page publique `/commander/{id}`** (lien à partager / à mettre en QR) : le client choisit
  *à emporter* ou *livraison*, un créneau ou « dès que possible », compose son panier et **paie en
  ligne** ; il suit sa commande par un **lien secret** (`?s=…`, actualisé toutes les 15 s).
- **Stocks respectés** : même décompte atomique que la commande à table (les portions du jour
  de la cuisine sont partagées). Commande **tout-ou-rien** (un plat manque → rien n'est réservé),
  stock réservé *avant* paiement et **rendu** si le paiement échoue ou si la réservation reste
  15 min sans paiement. La cuisine ne voit la commande qu'**une fois payée**.
- **Zone de livraison = rayon en km** autour de l'adresse du resto (distance **à vol d'oiseau**, pas
  par la route). Adresses géocodées **côté serveur** par la Base Adresse Nationale
  (`api-adresse.data.gouv.fr`, `GEOCODAGE_URL` pour un autre service) — seul le texte de l'adresse
  est envoyé. **Fail-closed** : service injoignable, adresse introuvable ou hors rayon → livraison refusée.
- **Réglages** (onglet « Livraison », patron) : modes actifs, pause, adresse, rayon, frais fixes,
  livraison offerte dès X €, minimum de commande, temps de préparation + trajet, horaires par jour
  (fuseau `Europe/Paris`). Tout est **recalculé serveur** (prix, frais, total, ouverture, créneau).
- **Paiement** : rail existant ; **en production (`RESTAURANT_ENV=prod`) sans rail utilisable la
  vente en ligne est refusée** (jamais de faux encaissement avec de vrais clients) ; hors prod, repli
  mock explicitement signalé « démo ».
- **Cuisine/bar** : les commandes apparaissent scindées par station avec 🥡/🛵 + n°, prénom et
  heure prévue ; la vente passe *prête* quand toutes ses stations le sont, puis le serveur/patron
  la passe *en livraison* → *terminée*. **Annuler** (patron seul) ne rembourse pas : le rail n'a pas
  d'API de remboursement, à faire à la main (l'interface le dit).
- Données client (nom, téléphone, adresse) stockées dans la base de la brique ; pas de purge automatique.

## Plan de salle & statuts de tables (v0.17.0, S269)

- **`/salle`** (onglet « Salle » du back-office) : les tables sur un plan, **déplaçables** au
  glisser-déposer (mode « Modifier le plan », patron), avec **forme** (carrée / ronde / rectangle),
  **places** et numéro. Position stockée en **% du plan** (indépendante de l'écran) ; une table
  sans position attend dans le plateau « non placées ».
- **Statut en direct**, calculé (`domaine.statut_table`) : **libre** · **commandé** (en
  préparation) · **en repas** · **à encaisser** (addition demandée) · **à clôturer** (tout réglé).
- **Appel serveur / demande d'addition** : deux boutons sur la page Addition du client
  (`POST /t/{code}/appeler`) → cloche 🔔 / € sur la table du plan, en temps réel ; le serveur
  « acquitte » l'appel. Effacé à la clôture de la table.
- Le **serveur** voit le plan et acquitte les appels ; **seul le patron** déplace les tables.

## Équipe & rôles (v0.16.0, S268)

Le **patron** (compte restaurateur) crée des membres d'équipe dans l'onglet **Équipe** :
prénom + rôle + code (4 caractères min., haché PBKDF2). Chaque membre se connecte sur
`/cuisine?resto=<id>` (`POST /auth/equipe`) et reçoit un jeton **limité à son restaurant**.

| Rôle | Peut |
|---|---|
| **cuisinier** | file de la **cuisine** (imposée serveur), changer le statut, régler les **portions** |
| **barman** | idem pour le **bar** |
| **serveur** | file (toutes stations), statuts, tables, addition, encaissement espèces, clôture, annulation |

**Liste blanche fail-closed** (`domaine.role_autorise`) : tout le reste (carte, prix, réglages,
tickets, avis, équipe, rail) → 403 ; un autre restaurant → 404. Un membre ne modifie d'un plat
que `stock` et `disponible`. Changer le code, changer le rôle ou désactiver un membre **révoque
ses anciens jetons** (version). Anti-brute-force sur la connexion équipe.

## Avis clients par QR (v0.10.0)

Le client laisse un **avis** (note **1–5 ⭐ + commentaire** optionnel) directement depuis la page
**Addition** de l'app de table — donc **via le QR**, sans compte, sans appli à installer. Le
restaurateur retrouve la **synthèse** dans un onglet **« Avis »** du back-office : **moyenne**,
nombre, et les derniers commentaires.

- **Souverain / interne** : aucun service tiers, aucune synchro Google (un *pont* Google Reviews
  resterait un incrément séparé, sur le modèle du pont agenda↔Google).
- **Un avis par convive et par visite** (table + session) : re-soumettre **corrige** le sien
  (upsert), jamais de doublon — index unique `(table, session, convive)`.
- **Note validée serveur** : `domaine.normaliser_note` borne à 1–5 (hors bornes → 400) ;
  `domaine.moyenne_notes` calcule la moyenne (arrondie à une décimale). Règles **pures**, testées.
- **Cloisonné** : `GET /restaurants/{id}/avis` est gardé par le propriétaire (404 sur le resto
  d'autrui). Dépôt client : `POST /t/{code}/avis` (capability du QR, respecte le code de table).

## Répartition flexible de l'addition (v0.9.0)

Jusqu'ici chacun ne pouvait régler que **ses propres plats**. Désormais le client choisit,
sur la page **Addition**, **comment** régler le reste de la table :

- **Chacun sa part** (`mode=part`, défaut historique) — règle le dû propre du convive ;
- **Partage égal** (`mode=egal`, `parts=N`) — divise le **total** en N parts égales ; chacun
  règle une part, le **dernier payeur absorbe le reliquat** → la somme tombe **juste** au
  centime (`1000 / 3 → 334 + 333 + 333`, jamais de centime orphelin) ;
- **Montant libre** (`mode=libre`, `montant_cents`) — « je mets 30 € » sur l'addition commune.

**Invariant clé — anti-surpaiement** : quel que soit le mode, le montant encaissé est
**recalculé serveur** et **toujours borné au reste GLOBAL** de la table. Impossible de payer
plus que ce que la table doit, ni de cumuler deux paiements libres au-delà du total.

Côté **domaine** (`domaine.py` pur, testé en microsecondes) : `parts_egales(total, n)` (partage
exact, résidu sur les premières parts) et `montant_a_encaisser(reste_global, mode, …)` (la
règle de plafonnement, source unique). Exposé par `POST /t/{code}/payer` et
`/restaurants/{id}/tables/{id}/paiement-especes` (mêmes champs `mode`/`parts`/`montant_cents`).

## Rejoindre la table par code (v0.8.0)

Réglage **opt-in** par restaurant (back-office → Réglages) : **« Demander un code pour
rejoindre une table »**. Désactivé par défaut → la table reste **ouverte** (tout scan du QR
commande directement, comportement historique inchangé).

Une fois activé, l'app client présente une **porte** :

- **Démarrer la table** (1er appareil) → génère un **code à 4 chiffres** affiché à l'écran,
  à partager avec la tablée. L'appareil reçoit un **jeton d'adhésion de session**.
- **Rejoindre** (appareils suivants) → saisir le code → jeton d'adhésion (fail-closed sur
  un mauvais code, anti-brute-force par table).

Le code **protège l'addition en cours** : commander, régler et consulter l'addition exigent
le jeton. Plusieurs appareils partagent **la même session** (l'addition est commune). À la
**clôture**, le numéro de session change et le code est effacé → les anciens jetons sont
automatiquement **invalidés** (le groupe suivant repart d'une table vierge).

Côté **domaine** : l'agrégat racine **`SessionDeTable`** (`domaine.py` pur) porte l'identité
`(table, numéro)` + le `code_pin` optionnel et la règle d'autorisation (`autorise(pin)`,
comparaison à temps constant). Le jeton d'adhésion est signé HMAC (`auth.creer_jeton_table`,
lié à `(table, session)`, stateless comme les sessions restaurateur). Réglage exposé par
`PATCH /restaurants/{id}` (`pin_requis`).

## UX client multi-pages & multi-convive (v0.7.0)

L'app client (ouverte par le QR) passe d'un long défilement à une **navigation multi-pages**
avec un **bottom-nav** : **Carte · Panier · Addition**.

- **Carte** : un **accueil en tuiles de catégories** + une **barre de recherche** (filtre tous
  les plats) → une **page catégorie** → une **fiche plat** (photo, description, **format**,
  **quantité**, **« pour qui ? »** et **note** libre par ligne).
- **Multi-convive correct** : un même téléphone peut porter **plusieurs convives** (ex. Thomas
  *et* Sarah). Le convive est choisi **à l'ajout** dans la fiche (« pour qui ? ») — fin du
  « tout sur une seule personne ». Le **Panier** récapitule **par convive** (sous-total chacun,
  notes, renommage), puis « Envoyer en cuisine » crée **une commande par convive** (la cuisine
  et l'addition restent organisées par personne).
- **Addition** : on règle la part de chaque convive porté par l'appareil (mock honnête).

Côté **domaine** (DDD pragmatique, au fil de l'eau) : un module **`domaine.py` PUR** (0 I/O)
pose l'objet-valeur **`Argent`** (centimes + devise), l'entité **`Convive`** (normalisation du
nom, source unique back+front) et le **groupage par convive** d'un panier — testés en
microsecondes (`test_domaine.py`). Une **note** par ligne est persistée (`lignes.notes`,
migration douce) et remonte dans la file cuisine et l'addition.

## Stock & rupture automatique (v0.6.0)

Un plat peut porter un **stock** optionnel (unités restantes). `null` = **illimité** (défaut,
comportement inchangé) ; un entier (ex. « Côte de bœuf : 6 ») est **décompté
ATOMIQUEMENT** à chaque commande (`UPDATE … SET stock = stock - q WHERE stock >= q`), donc
**jamais de survente** même en commandes simultanées. À **0**, le plat **disparaît
automatiquement** de la carte client (et n'est plus commandable → `400`), et porte un badge
**« Épuisé »** au back-office (il n'est pas supprimé : un **réapprovisionnement** le fait
réapparaître). Réglé au back-office (bouton **Stock** : un nombre, ou vide = illimité) et via
les capacités `restaurant_plat_ajouter/_modifier` (param `stock`).

**Temps réel** : une rupture provoquée par une commande est **poussée à toutes les tables
ouvertes** du resto (nouveau canal WebSocket `carte:{restaurant_id}` auquel chaque client
s'abonne en plus de sa table) → la carte se rafraîchit en direct, sans recharger la page.

## Formats / tailles (v0.5.0)

Un plat peut avoir plusieurs **formats** (ex. bière **25cl / 50cl / 1L / girafe 2,5L**), chacun
avec son prix. Le prix de carte affiché devient « **dès** X » (le moins cher). Côté **client**,
chaque taille a sa ligne d'ajout ; à la commande, la **taille choisie** est envoyée et l'addition
enregistre le **nom + prix du format** (snapshot, ex. « Carlsberg (50cl) — 7 € »). Sans formats,
le plat reste à prix unique (comportement inchangé). Édition dans le back-office (bouton
**Formats** : `25cl=3.50, 50cl=7, 1L=13, Girafe 2,5L=28` ; vider = repasser en prix unique) et via
les capacités `restaurant_plat_ajouter/_modifier` (param `formats`). Stockés en JSON sur le plat.

## Transparence des frais (v0.23.0, S278)

- **Aucun frais ajouté au client** : il paie l'addition + le pourboire qu'il choisit. Le pourboire n'est
  **jamais présélectionné** (défaut « Sans » = 0, remis à 0 après chaque paiement) ; test de non-présélection.
- Onglet **Mes frais** (back-office) : par mois et par paiement carte (table + emporter/livraison), commission
  plateforme (taux réel `RESTAURANT_COMMISSION_BPS`) + frais carte **estimés, supportés par la plateforme** (`fees_collector: application` : indicatifs, NON déduits du net ; `RESTAURANT_FRAIS_STRIPE_A_CHARGE=restaurant` pour les déduire) (`RESTAURANT_STRIPE_BPS`=150,
  `RESTAURANT_STRIPE_FIXE_CENTS`=25 par défaut), net estimé, coût effectif. `GET /restaurants/{id}/frais?mois=AAAA-MM`
  et `/frais/export` (CSV `;`, virgule décimale). Espèces/démo exclus ; remboursements non déduits (limite assumée).

## Plan de salle modifiable à la main (v0.22.0, S276)

- **Ajouter une table depuis le plan** (mode « Modifier le plan », patron) : nom facultatif, **forme**
  (carrée, ronde, rectangle, **ovale, longue/banquet, comptoir/bar**) et places (proposées selon la
  forme, bornées 1–30). La table apparaît sur le plan, à glisser ensuite. Suppression possible.
- **Deux identifiants distincts** : le **numéro interne** (`numero_interne`) est attribué par le
  restaurant dans l'ordre (1, 2, 3…), **fixe** — jamais modifiable via l'API, **jamais réutilisé**
  même après suppression (compteur `prochain_numero_table` sur le restaurant) ; le **nom affiché**
  (`numero`, ex. « Terrasse 3 ») est choisi et modifiable à tout moment. Sans nom, le nom = le numéro
  interne. Les tables existantes sont numérotées au démarrage dans l'ordre de création.
- `POST /restaurants/{id}/tables` accepte `numero` (nom), `forme`, `places`, `x`, `y` (tous
  facultatifs) ; `numero_interne` est renvoyé par la création, la liste et `/salle`.

## Durcissement (v0.21.0, S273)
- **Verrou par station** : un cuisinier ne change que les commandes `cuisine`, un barman que `bar` (403 sinon) ; le patron garde la main. Vaut aussi pour les commandes d'emporter/livraison.
- **Audit des routes publiques** (`test_durcissement.py`) : toute route sans compte est listée et justifiée ; une nouvelle route non listée fait échouer le test. Un QR ne donne accès qu'à SA table (autres tables, jetons croisés, surfaces staff).
- **`/sante`** lit la version dans `manifest.json`.
- **RGPD** : une vente terminée/annulée depuis plus de `retention_jours` (défaut 30, 1–3650, réglable dans Livraison) perd nom, téléphone, adresse, position, notes (et le prénom recopié dans ses commandes). Montants et lignes conservés. La purge s'exécute à la lecture des ventes et à la création d'une vente (pas de tâche de fond).

## Multi-tenant (cloisonnement)

`Compte → Restaurant(s) → Tables / Plats / Commandes / Paiements`. Toute lecture/écriture
côté restaurateur exige le compte propriétaire (**fail-closed** : un restaurateur reçoit
un `404` sur le restaurant d'un autre, on ne révèle même pas son existence). Prouvé par
`test_isolation.py`.

## Paiement

Incrément 1 = **mock** assumé (aucun flux d'argent réel, libellé « démo » côté UI). Le
montant est recalculé **côté serveur** (jamais soumis par le client). Incrément suivant :
**Stripe Connect** réel (les fonds vont au restaurateur).

## Réglages (env)

| Variable | Rôle | Défaut |
|---|---|---|
| `RESTAURANT_DB` | chemin SQLite | `/data/restaurant.db` |
| `RESTAURANT_SECRET` | signature des sessions (HMAC) | dev non secret — **à définir en prod** |
| `RESTAURANT_ENV` | `prod` ⇒ refuse de démarrer avec le secret de dev | vide (dev) |
| `RESTAURANT_SESSION_TTL` | durée de session (s) | `2592000` (30 j) |
| `RESTAURANT_MAX_TENTATIVES` | tentatives d'auth par fenêtre de 5 min | `10` |
| `RESTAURANT_PUBLIC_URL` | base d'URL des QR (vue du smartphone) | déduite de la requête |
| `CORS_ORIGINS` | origines navigateur autorisées (CSV) | `*` |
| `RESTAURANT_KEY` | clé de service (pilotage carte par le Cœur/MCP) ; **vide ⇒ /service éteint** | vide |
| `VISION_URL` / `VISION_KEY` | brique OCR pour l'import de carte | `…:5960` / vide |
| `GATEWAY_URL` / `GATEWAY_KEY` / `GATEWAY_MODEL` | LLM (structuration de carte + résumé de soirée) ; repli honnête si absent | Gateway / vide / modèle gratuit |

## Tests

```bash
python -m pytest -q   # auth, isolation multi-tenant, parcours, temps réel, QR,
                      # clôture/TVA/sécurité/catégories/pourboire (test_vendable)
```

## Limites assumées

- Paiement **mock** → Stripe Connect Express dans une brique `paiements` séparée (incrément final) ;
- pilotage par le Cœur câblé via clé de service (mono-utilisateur) ; isolation par restaurateur
  côté Cœur = épopée multi-tenant à venir ;
- l'import de carte dépend de la brique `vision` (OCR) + Gateway (LLM) : sans elles, repli honnête ;
- interface **FR / EN** (extension multilingue ultérieure).


## Paiement par carte (S275)
Rail Stripe actif : `/t/{code}/payer` et `/r/{id}/vente/commander` renvoient `a_payer` + `paiement{client_secret, cle_publique}` ; la page ouvre le Payment Element Stripe. La vente/l'addition ne sont réglées qu'après `…/confirmer` (le serveur relit le rail) ou par le **réconciliateur** (toutes les 20 s, `RESTAURANT_RECONCILIATEUR=0` pour le couper), qui annule aussi les paiements ouverts expirés (15 min vente, 30 min table). Rail mock : comportement inchangé (payé d'emblée, bandeau démo). Prérequis HP : `STRIPE_PUBLISHABLE_KEY=pk_test_…` dans le `.env` racine.

## S277 — abandon de vente, remboursement partiel, alerte
- `POST /r/{rid}/vente/suivi/{code}/abandonner` : le client ferme la fenêtre de carte → paiement annulé au rail, stock rendu tout de suite (course « payé entre-temps » = commande honorée ; rail injoignable = on attend).
- Rail : `POST /paiements/{id}/rembourser {montant_cents}` (partiel, cumulable, plafonné au payé ; `rembourse_cents`). L'écart d'un paiement de table devenu trop grand est désormais rendu automatiquement.
- `GET /restaurants/{rid}/paiements/en-attente?minutes=5` (PATRON) + log `[S277]` du réconciliateur pour les paiements carte bloqués.
- Reste S277 : test navigateur du Payment Element sur le HP (labo).

## S277b — délai de retrait selon la charge de la cuisine
Le délai « dès que possible » et les créneaux à emporter/livraison ne sont plus fixes : `max(prep_min, charge des postes)`. La charge = portions encore `en_cuisine` par poste (cuisine/bar), **sur place ET autres ventes payées**, + la commande demandée ; les postes travaillent en parallèle. Réglages PATRON : `min_par_plat` (min de travail par portion, défaut 3) et `cuisiniers` (par poste, défaut 1) ; `prep_min` reste le plancher. Le serveur re-vérifie le créneau à la commande avec la charge réelle (422 + premier créneau possible). La disponibilité des produits reste gérée par le stock (rupture = plat retiré, réservation atomique).

## S280 — fidélité + fichier client rendu au restaurateur
Page publique `/fidelite/{id}` ; réglages PATRON (`fidelite/config` : `actif`, `points_par_euro`, `seuil_recompense`, `recompense`) ; onglet « Fidélité » du back-office.
- **Identifiant au choix : e-mail OU téléphone**, vérifié par un code à 6 chiffres (10 min, 5 essais, usage unique, limité par IP **et** par identifiant). Le **consentement RGPD explicite** est obligatoire avant tout envoi. Le canal SMS n'est proposé que s'il peut réellement partir (`rappels.sms_configure()`, donc inactif tant que Twilio n'est pas branché) ; un code qui ne part pas ne laisse aucun client en base. Jeton client signé (`X-Fidelite`, 180 j), cloisonné par restaurant.
- **Points = paiement CARTE confirmé seulement** (`moyen='rail'`, donc relu `paye` côté rail ; espèces/mock/pourboire exclus). `POST fidelite/crediter/table` (paiements carte du convive à la table, 3 h) et `crediter/vente` (code de suivi). Idempotent par paiement (`fidelite_mouvements.ref` UNIQUE, conservée sans donnée perso après effacement : pas de re-crédit).
- **Récompense** : le restaurateur la remet (`POST fidelite/clients/{id}/recompense`, retrait atomique des points).
- **Le fichier est au restaurateur** : liste + export CSV (champs libres neutralisés contre l'injection de formule). **Effacement RGPD** à la demande du client (`DELETE fidelite/moi`) ou du restaurateur.
- Limite connue : un remboursement postérieur au crédit ne retire pas les points. Au comptoir (espèces) : pas de points (non confirmé par le rail).

## S281 — intégration aux caisses existantes (API caisse)
Doc : `/api/caisse/v1/docs` ; spec : `/api/caisse/v1/openapi.json` ; exemple : `exemples/caisse_simulee.py` ; onglet « Caisse » du back-office. Format générique JSON (pas de connecteur propriétaire : l'accès sandbox d'un éditeur reste à valider avec le premier client).
- **La caisse pousse** `POST /api/caisse/v1/additions` `{ref, table, lignes[{nom, prix_cents, quantite}], convive?}` avec une **clé API par restaurant** (`rk_…`, montrée une fois, empreinte SHA-256 seule stockée, révocable, 120 appels/min). L'addition devient une commande « servie » (jamais en cuisine) : l'addition, le paiement carte, le partage, la TVA, le pourboire et la réconciliation existants s'appliquent tels quels. Total recalculé serveur.
- **Idempotence par `ref`** : rejeu identique → 200 sans doublon ; modifiée → remplacée tant que RIEN n'est payé ; sinon 409. `GET`/`DELETE /additions/{ref}` (annulation refusée si payé, même en partie).
- **Webhook sortant signé** (`X-Resto-Signature: t=…,v1=HMAC_SHA256(secret, t.corps)`, anti-rejeu 5 min), événements `addition.payee` (table soldée, écrit dans la MÊME transaction que le paiement : jamais l'un sans l'autre), `addition.cloturee`, `ping`. Livraison au moins une fois, reprises 1 min → 12 h puis `echoue` visible. Garde SSRF à la création ET à chaque envoi (pas d'IP privée/locale, pas de redirection) ; `RESTAURANT_WEBHOOK_PRIVE=1` ne se met qu'au labo.
- **Journal des appels** (500 derniers par restaurant) dans le back-office.
- Limite : `addition.payee` part quand la **table entière** est soldée (si des commandes QR coexistent avec l'addition de la caisse).

## Badge à la table (S291)

Facultatif : avec `BADGEUSE_URL` et `BADGEUSE_API_KEY`, la page de table propose un badge (brique
`briques/badgeuse`). Le surnom devient le convive, la salle montre qui doit quoi, la fidélité suit avec
l’accord de la personne. Sans ces réglages ou si la badgeuse est en panne, rien ne change.

## Soirées à thème entre tables (S292)

Blind test, culture générale ou thème libre, à 4 choix. Modes : une réponse par table, ou chacun joue.
- **Préparer** (patron) : back-office → « Soirées » (`/soirees?resto=…`) ; l'IA propose, on relit.
- **Animer** (patron ou serveur) : même écran ; lien « Grand écran » pour une télé.
- **Jouer** : bandeau sur la page de la table (QR habituel). Sous `/t/{code}/…`, rien à ouvrir au tunnel.
- La bonne réponse ne sort qu'après la révélation, la référence du morceau jamais. Aucune musique n'est
  stockée ni diffusée. Déclarer la soirée à la SACEM. Soirée oubliée close après 12 h, effacée après 12 mois.
- Assistant : capacités `restaurant_soiree_*`.
