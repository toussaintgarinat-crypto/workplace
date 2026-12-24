# S287 — Entreprise active dans l'assistant

## Intention
Gérer plusieurs entreprises sans jamais mélanger leurs informations. On choisit une entreprise
et on travaille dedans avec l'assistant, sur le web et sur Telegram.

## Comportement
**Web.** Au-dessus des conversations : `[ Général ] [ YOP ] [ … ]` (une case par structure Forge).
Cliquer filtre la liste des conversations ; une nouvelle conversation appartient à l'entreprise
choisie. Le nom de l'entreprise reste affiché dans la conversation.

**Telegram.** Un contact (bot) par entreprise. Le bot actuel reste « Général ».

**Porte fermée** (proposition, à confirmer à la relecture). Dans une conversation d'entreprise,
l'assistant ne lit et n'écrit que les données de cette entreprise. Une demande sur une autre
reçoit : « Tu es dans YOP, change d'entreprise. »

**Agenda.** Un calendrier par entreprise (la brique Agenda sait déjà en avoir plusieurs).
En « Général », tous les rendez-vous sont réunis. Dans une entreprise : lecture et écriture de
son calendrier. Ce qu'on y voit des autres calendriers est **réglable par entreprise**, sur le
web (jamais par l'assistant) :
- « Occupé » (défaut) : l'horaire seul, ni titre, ni lieu, ni participants, ni documents ;
- « Détail » : les autres rendez-vous en entier, en lecture seule ;
- « Rien » : seul le calendrier de l'entreprise.

Le réglage vaut aussi pour le bot Telegram de l'entreprise.

## Non-buts
- Isoler des personnes entre elles (les droits d'accès ne changent pas).
- Faire voir sur l'écran web le contenu des pôles créé sous le compte de l'assistant (autre chantier).
- Un compte Stripe par entreprise. Échéances URSSAF/TVA/CFE (chantier suivant).

## Approches (partie technique)
1. Un compte Forge par entreprise : tout est séparé d'office, mais le cumul TVA et l'écran web
   ne verraient plus l'ensemble. Écartée.
2. **Retenue** : le Cœur impose l'entreprise de la conversation, l'adaptateur Forge vérifie chaque
   action, et ce qui n'est pas vérifié est fermé. Livrable par lots, sans grosse migration.
3. Une colonne « entreprise » dans toutes les tables de Forge d'un coup : trop long, trop risqué.

## Règles
- L'entreprise est attachée à la conversation à sa création et ne change plus. Le modèle
  (LLM) ne la choisit pas et ne peut pas la remplacer.
- Liste blanche : en mode entreprise, seules sont proposées ET exécutées les capacités déclarées
  cloisonnables, plus la recherche web et le calcul. Tout le reste est refusé, y compris mail,
  documents généraux, mémoire et souvenirs proactifs de l'assistant.
- L'adaptateur vérifie que l'objet visé (facture, prospect, contrat, pôle…) appartient à
  l'entreprise, y compris pour les actions par identifiant. Doute ou erreur de lecture = refus.
- Une confirmation ou une approbation d'action nomme l'entreprise.
- « Général » garde le comportement actuel, vue d'ensemble comprise.

## Lots (chacun livrable et testé seul)
1. **Verrou + boutons web + gestion courante** : factures, devis, TVA, identité d'émetteur, CRM,
   relances (limitées à l'entreprise), lien de paiement, contrats, OKR, sprints, tâches, agenda.
2. **Telegram** : un bot par entreprise, jetons dans le `.env` du serveur
   (`id_de_structure:jeton`). Le rattachement de la personne au bot principal vaut pour les autres.
   Historique séparé par bot. Les approbations restent sur le bot principal.
3. **Ce qui est encore en commun** : documents et RAG (par les pôles de l'entreprise), base de
   connaissances (nouveau champ entreprise), mémoire Forge. L'existant sans entreprise reste
   visible en Général seulement.

Les autres capacités restent fermées en mode entreprise jusqu'à un lot ultérieur.

## Critères de réussite
- Avec deux structures de test A et B remplies, dans A : aucune capacité ouverte ne renvoie ni ne
  modifie un objet de B, même en donnant son identifiant (test automatique, capacité par capacité).
- Une capacité ajoutée au manifeste sans déclaration de portée est fermée (test).
- Le fil d'une conversation de A n'apparaît ni dans B ni dans le bot de B, historique croisé compris.
- Preuve en réel : clic sur YOP, création d'un devis, refus d'une demande sur B ; idem par Telegram.

## Points de départ dans le code
- `core/routers/assistant.py` (chat, méta du fil), `core/journal_conversations.py`
  (méta et historique croisé), `core/assistant.py` (souvenirs proactifs, liste d'outils),
  `core/outils.py::_executer` (contrôle à l'exécution), `core/dashboard.html`.
- `briques/forge/main.py` (`_carte_poles`, `_structure_cible`), `briques/forge/gestion.py`.
- `briques/connexion/adaptateurs.py` (un seul `TELEGRAM_BOT_TOKEN` aujourd'hui), `pont.py`.
- Le routage d'entretien Forge (`core/entretien_routage.py`) court-circuite le LLM : il doit
  respecter le verrou aussi.

## Laissé au réalisateur
Forme de la déclaration de portée, transport de l'entreprise vers l'adaptateur, rendu des boutons.
