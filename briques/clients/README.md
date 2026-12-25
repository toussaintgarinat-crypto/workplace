# Brique « clients » — espace clients (S288)

Un devis Forge devient un projet : échéancier, accord en ligne, paiement par étapes.

| Port | Application | Accès |
|---|---|---|
| 6330 | `main.py` — gestion | privé, `X-API-Key = CLIENTS_KEY` (fermé si absente) ; onglet « Clients » du Cœur |
| 6340 | `public.py` — page du client | publiable sur internet, sans Cloudflare Access ; lien secret de 30 jours |

## Réglages (`.env` racine)

| Variable | Rôle |
|---|---|
| `CLIENTS_KEY` | clé de gestion, partagée avec le Cœur (`openssl rand -hex 32`) |
| `CLIENTS_PUBLIC_URL` | adresse publique de la page (ex. `https://clients.example.org`) |
| `STRIPE_SECRET_KEY` | carte ; partagée avec `paiements` |
| `CLIENTS_STRIPE_WEBHOOK_SECRET` | secret du webhook `…/stripe/webhook` (événement `checkout.session.completed`), propre à cette adresse |

Sans les deux dernières, seul le virement est proposé. L'IBAN vient de l'identité d'émetteur dans Forge.

## Tests

`pytest` ici. Les tests de carte sont ignorés si `stripe` n'est pas installé
(`pip install -r requirements.txt`).
