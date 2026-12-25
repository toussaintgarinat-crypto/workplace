# Brique « clients » — espace clients (S288)

Un devis Forge devient un projet : échéancier, accord en ligne, paiement par étapes.

| Port | Application | Accès |
|---|---|---|
| 6330 | `main.py` — gestion | privé, `X-API-Key = CLIENTS_KEY` (fermé si absente) ; onglet « Clients » du Cœur |
| 6340 | `public.py` — page du client | publiable sur internet, sans Cloudflare Access ; lien secret de 30 jours |

## Réglages

`CLIENTS_KEY` va dans le `.env` racine (partagée avec le Cœur, `openssl rand -hex 32`).

Le reste va dans `briques/clients/public.env` (modèle : `public.env.example`), le seul fichier que
lit le conteneur exposé :

| Variable | Rôle |
|---|---|
| `CLIENTS_PUBLIC_URL` | adresse publique de la page (ex. `https://clients.example.org`) |
| `STRIPE_SECRET_KEY` | clé restreinte : Checkout Sessions, PaymentIntents, PaymentMethods |
| `CLIENTS_STRIPE_WEBHOOK_SECRET` | secret du webhook `…/stripe/webhook`, propre à cette adresse |
| `CLIENTS_SEPA` | `1` pour le prélèvement, après avoir activé SEPA dans Stripe |

Sans Stripe, seul le virement est proposé. Le port 6340 n'écoute que sur la machine (tunnel local).

Événements du webhook : `checkout.session.completed`, `payment_intent.processing`,
`payment_intent.succeeded`, `payment_intent.payment_failed`, `charge.dispute.created`.

L'IBAN vient de l'identité d'émetteur dans Forge (assistant : « change l'IBAN de … »). Une facture
déjà émise garde l'ancien sur son PDF ; la page, elle, affiche le nouveau.

## Prélèvement SEPA

Au premier paiement par prélèvement, le client signe le mandat sur la page de Stripe. Ensuite, pour
chaque étape facturée, le bouton « Prélever » débite son compte. La banque répond en quelques jours ;
un refus ou une contestation est signalé dans le projet. Le client peut retirer son autorisation.

## À savoir

- Un devis ne donne qu'un projet ; un projet non accepté se supprime pour recommencer.
- À la création, l'identité d'émetteur et le régime de TVA sont vérifiés : un devis que Forge ne
  pourrait pas facturer est refusé avant que le client ne le voie.
- L'IBAN affiché est celui de Forge au moment où le paiement est demandé.
- La page suit la facture : soldée ou annulée dans Forge, l'étape change.
- Un paiement en trop est signalé dans le projet ; le remboursement se fait dans Stripe.

## Tests

`pytest` ici. Les tests de carte sont ignorés si `stripe` n'est pas installé
(`pip install -r requirements.txt`).
