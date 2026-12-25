# S289 — Diriger une entreprise depuis Telegram

Statut : périmètre validé le 2026-12-26 (photos et PDF inclus).

## Intention

« Il faut que je puisse diriger l'entreprise à travers Telegram et l'assistant de l'entreprise. »
Une fonction qui n'existe qu'à l'écran n'est pas finie.

## Inventaire (constaté dans le code le 2026-12-26)

### Ce que l'assistant d'entreprise sait faire
- Devis et factures (créer, modifier, transformer, envoyer, statut), relances, CRM.
- Contrats, OKR, sprints, tâches ; identité d'émetteur ; suivi de la franchise de TVA.
- Espace clients en entier (12 actions).
- Agenda, recherche web, et le mail si l'entreprise a son adresse.

### Ce qu'il ne sait pas faire

**Te prévenir et échanger avec toi**
1. Aucun message quand un client accepte, valide, paie, ou qu'un prélèvement échoue.
2. Les photos et fichiers envoyés au bot sont ignorés (texte et vocal seulement).
3. Il ne renvoie pas le PDF d'un devis ou d'une facture dans la conversation.
4. Les demandes d'approbation arrivent sur le bot principal, pas sur celui de l'entreprise.

**Forge : 153 actions sur 196 lui sont fermées**

| Famille | Actions | Cloisonnement par entreprise |
|---|---|---|
| Dépenses, recettes, prévisions | budget_*, previsions_* | prêt (par pôle) |
| Dossier de l'entreprise, pôles | venture_dossier, venture_modifier, pole_* | prêt |
| Incidents, réseaux sociaux | incidents_*, social_* | prêt (par pôle) |
| Audits, DAG, entretien | audit_*, dag_*, entretien_* | prêt ou presque |
| Documents, base de connaissances, veille, mémoire | documents_*, kb_*, rag_*, veille_*, memoire_* | **absent** : données communes à toutes les entreprises |
| Juridique, contenu, SEO, prospection | juridique_*, contenu_*, seo_*, prospection_* | ne lisent rien d'une autre entreprise a priori, à vérifier une par une |
| Équipe, agents, automatisations, webhooks, IMAP, paiements d'abonnement, staging | | réglages de la plateforme, à garder hors de l'entreprise |

**Briques hors Forge, fermées en entreprise**
Signature électronique, courrier recommandé, documents (Ingestion), transcription, automatisations
planifiées (`declencheur_*`). Aucune n'enregistre à quelle entreprise appartient un élément.

**N'existe nulle part**
Échéances URSSAF, TVA, CFE et leurs rappels.

## Contrainte

En entreprise, tous les outils autorisés sont présentés au modèle à chaque message (la porte
progressive est coupée, `core/assistant.py`). Il y en a déjà une soixantaine. En ouvrir cent de plus
ferait payer plus cher et choisir moins bien.

## Approches

- **A. Tout ouvrir d'un coup.** Rapide à décrire ; choix d'outil dégradé, cloisonnement à vérifier
  sur plus de cent routes, et les données communes fuiraient d'une entreprise à l'autre.
- **B. Par usage quotidien, un sprint à la fois.** Recommandé : chaque lot s'essaie sur Telegram.
- **C. Un outil générique « appelle n'importe quelle route ».** Contourne la porte fermée
  (`portee.py`) et les approbations. Écarté.

## S289 (approche B)

**Lot 1 — Être prévenu.** L'espace clients envoie, sur le bot de l'entreprise : devis accepté ou
refusé, livrable validé, paiement reçu (carte, prélèvement), paiement refusé ou contesté. Un envoi
raté n'empêche jamais l'action du client ; il est réessayé.

**Lot 2 — Photos et fichiers, dans les deux sens** (ajouté à la demande du 2026-12-26).
Une photo ou un fichier envoyé au bot de l'entreprise est gardé tel quel, son texte est lu, et il est
rangé dans cette entreprise : l'assistant peut le retrouver, le lire et le renvoyer. « Envoie-moi la
facture 0003 » : le PDF arrive dans Telegram. Jamais un document d'une autre entreprise. 20 Mo au plus
à la réception. Le bot principal ne range pas de fichiers : il renvoie vers le bot de l'entreprise.

**Lot 3 — Approuver au même endroit.** Les boutons d'approbation arrivent sur le bot de l'entreprise,
avec les mêmes vérifications d'identité que sur le bot principal (approbateur explicite, chat privé).
Les actions destructives, qui demandent un code, restent sur le bot principal.

**Lot 4 — Argent et dossier.** Dépenses, recettes, prévisions, dossier de l'entreprise, pôles :
`PORTEE` + `entreprise` au manifeste (sans `venture_modifier`, qui peut écraser l'identité légale), un test de refus par route (objet d'une autre entreprise → 403).

**Critère de réussite** : depuis le bot YOP, sans écran : note une dépense, reçois le PDF d'une
facture, envoie la photo d'un ticket et retrouve-la, approuve un envoi ; et un message arrive quand le client de test accepte son devis.

**Hors sprint, dans l'ordre proposé**
- S290 : échéances URSSAF, TVA, CFE (il faudra ta périodicité de déclaration).
- S291 : signature et courrier recommandé par entreprise.

## Mes choix, à corriger au besoin
- Messages d'alerte sur le bot de l'entreprise, pas par e-mail.
- Les réglages de la plateforme restent réservés au bot principal.
- Le montant d'une dépense saisie à la voix est répété avant d'être enregistré.
