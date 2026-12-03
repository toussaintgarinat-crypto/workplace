# Runbook — adresse stable de Documenso (le jour où le nom de domaine existe)

**But** : remplacer le tunnel jetable (`*.trycloudflare.com`, lancé depuis le Mac, change à chaque relance) par une
adresse stable `https://signature.<ton-domaine>` servie par le HP, pour que des signataires extérieurs puissent signer.
**Prérequis déjà prêts** : `briques/signature/docker-compose.tunnel.yml` (service `cloudflared`, tag épinglé), ce guide.
**Coût** : le domaine (~10 €/an) ; le tunnel Cloudflare nommé est gratuit.
(Les noms de menus Cloudflare changent parfois : si un libellé diffère, chercher « Tunnels » dans Zero Trust.)

## A. Ce que tu fais (je ne peux pas le faire à ta place : compte, paiement, DNS)
1. **Acheter le domaine** chez un registrar (ex. Cloudflare Registrar, OVH, Gandi…).
2. **Créer un compte Cloudflare** (gratuit) et **ajouter le domaine** (« Add a site », plan Free).
3. **Changer les serveurs de noms (nameservers)** du domaine chez le registrar pour ceux donnés par Cloudflare
   (inutile si le domaine est acheté chez Cloudflare). Attendre que Cloudflare affiche « Active » (minutes à heures).
4. Dans Cloudflare → **Zero Trust** (demande un moyen de paiement mais le plan Free est à 0 €) → **Networks → Tunnels →
   Create a tunnel** (type Cloudflared), nom `workplace-signature`.
5. **Copier le jeton du tunnel** (longue chaîne après `--token`). Me le donner, ou le mettre toi-même dans
   `briques/signature/.env` du HP : `CLOUDFLARE_TUNNEL_TOKEN=...`
6. Dans le tunnel → **Public hostname** : sous-domaine `signature`, domaine = le tien, **Service** `HTTP` →
   `documenso:3000`. Enregistrer.

## B. Ce que je fais ensuite (sur ton accord, sur le HP)
1. `cd ~/workplace/briques/signature` ; sauvegarder `.env` (`cp .env .env.avant-domaine`).
2. Ajouter dans `.env` : `CLOUDFLARE_TUNNEL_TOKEN=...` et passer
   `DOCUMENSO_PUBLIC_URL=https://signature.<ton-domaine>` (c'est `NEXT_PUBLIC_WEBAPP_URL` : les liens des e-mails).
3. `docker compose -f docker-compose.yml -f docker-compose.tunnel.yml up -d cloudflared documenso`
   (recrée Documenso avec la nouvelle URL ; coupe Documenso ~30 s).
4. **Vérifier** : `curl -I https://signature.<ton-domaine>/signin` → 200 ; le tunnel apparaît « Healthy » dans Cloudflare.
5. Arrêter l'ancien tunnel jetable sur le Mac (`pkill -f "cloudflared tunnel --url"`).
6. **Preuve réelle** : refaire un envoi de signature, ouvrir le lien reçu **depuis un téléphone en 4G** (hors du
   réseau local), signer, vérifier le statut `signed` côté brique.

## C. Points d'attention
- **Les e-mails déjà envoyés** contiennent l'ancien lien jetable : les demandes en cours devront être renvoyées.
- **Le webhook Documenso → brique** reste interne (`http://signature:6290/webhook/documenso`) : rien à changer.
- **Sécurité** : la page de connexion de Documenso devient publique (inscriptions déjà fermées :
  `NEXT_PUBLIC_DISABLE_SIGNUP=true`). Option : règle Cloudflare (WAF / limitation de débit) sur `/signin` ; ne jamais
  exposer les ports 6290 (brique) ni le Cœur par ce tunnel.
- **Envoi des e-mails** : tant que l'expéditeur est le Gmail du propriétaire, rien à faire. Avec une adresse sur le
  domaine, ajouter SPF/DKIM/DMARC chez Cloudflare DNS pour éviter le dossier spam.
- **Retour arrière** : remettre `DOCUMENSO_PUBLIC_URL` d'avant (`.env.avant-domaine`), `docker compose up -d documenso`,
  `docker compose -f docker-compose.yml -f docker-compose.tunnel.yml stop cloudflared`.
- **Alternative sans domaine** : Tailscale Funnel (URL `xxx.ts.net`, gratuit ; statut bêta à vérifier).
