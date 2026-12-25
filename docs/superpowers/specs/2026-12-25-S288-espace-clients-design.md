# S288 — Espace clients : devis avec échéancier, accord en ligne, paiement par étapes

## Intention
Les clients de YOPⁿ, pros ou particuliers, demandent un site, une application ou un système IA.
Il faut leur proposer un devis, obtenir leur accord, se faire payer en plusieurs fois et leur
montrer où en est le travail, sur une page à eux.

Inspiré d'avocat-v2 : accès par lien sans compte, accord conservé comme preuve.

## Approches
- **A (choisie)** : une page client dans une brique Workplace ; devis, factures et encaissements
  restent dans Forge. Une seule facturation.
- **B** : réutiliser avocat-v2. La page existe, mais deux facturations et un vocabulaire d'avocat.
- **C** : étendre Forge. Tout au même endroit, mais il faudrait ouvrir aux clients un outil
  aujourd'hui protégé.

## Parcours
1. Vous créez un projet client dans l'espace d'une entreprise et le reliez à un devis Forge.
2. Vous choisissez un échéancier, puis copiez le lien du client.
3. Le client lit le devis et l'échéancier, puis accepte ou refuse en saisissant son nom.
4. Vous demandez le paiement de l'acompte ; le client paie.
5. Pour chaque étape : vous déposez le livrable, le client le valide, vous demandez le paiement.
6. Solde payé : vous remettez la livraison finale.

## Échéancier
| Modèle | Proposition |
|---|---|
| Site | 40 % à l'accord, 60 % à la livraison |
| Projet par lots | acompte, puis un paiement par lot de tâches |
| Paiement étalé | plusieurs montants à dates fixes |

Chaque ligne (libellé, montant HT, condition) se modifie avant l'envoi. La somme doit égaler le
HT du devis au centime près. Après l'accord, l'échéancier est figé : un changement demande un nouveau
devis.

## La page du client
- Lien secret avec date d'expiration, révocable ; on peut en générer un nouveau.
- Montre le devis, les étapes et leur état, les livrables, les factures **émises** (jamais les
  brouillons) et le bouton de paiement de la facture due.
- Accord : nom saisi, date, adresse IP, copie figée du devis et de l'échéancier, et son empreinte.
  Une seule décision par devis.
- Accessible depuis internet sur une adresse dédiée (proposition : `clients.yourownpro.com`).
  Seule cette page est publique ; la gestion reste protégée.

## TVA
YOPⁿ est en franchise, mais la TVA doit fonctionner : seuil dépassé, ou autre entreprise
assujettie. Les factures d'étapes reprennent les taux du devis. L'échéancier se répartit sur le
**HT** : la somme des étapes égale le HT du devis au centime près, taux par taux. La TVA est
arrondie sur chaque facture ; le total TTC peut donc différer du devis de quelques centimes, et la
page l'affiche. Forge reste juge du régime (franchise ou assujetti) au moment d'émettre.

## Livrables
Première version : un lien par livrable. Chaque étape garde une **liste** de livrables typés, pour
ajouter des fichiers plus tard sans reprendre les données.

## Paiement
- **Virement** : IBAN et référence affichés ; vous marquez le paiement reçu.
- **Carte** : page de paiement Stripe, montant TTC de la facture. Bouton absent tant que Stripe
  n'est pas configuré. Un paiement confirmé par Stripe est enregistré une seule fois.
- Chaque paiement est enregistré dans Forge. Une facture naît dans Forge quand vous demandez le
  paiement d'une étape, jamais sans votre action.

## Gestion (votre côté)
- Liste des projets et état de chacun, dans l'espace de l'entreprise (web).
- L'assistant sait lister les projets, dire ce qui attend un paiement et préparer un projet.
  Envoyer au client ou demander un paiement exige votre accord.
- Un projet appartient à une entreprise et n'est jamais visible depuis une autre.

## Hors de cette première version
Envoi de fichiers en livrable (prévu plus tard), messages avec le client, historique des versions d'un livrable, temps passé, signature
électronique, relances automatiques, abonnement de maintenance.

## Laissé au plan
Découpage des factures d'acompte et de solde dans Forge (mentions légales, déduction des acomptes
sur la facture finale), stockage des livrables (lien ou fichier), port et nom de la brique.

## Avant le premier client réel
Compte Stripe activé (réglages en mode test à ce jour), IBAN renseigné dans Forge, adresse
publique créée chez Cloudflare.
