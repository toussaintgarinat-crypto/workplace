# Brique signature

Signature électronique de PDF via **Documenso** (non modifié, AGPL-3.0), pilotée par un wrapper FastAPI (6290).
Voir `docs/decisions/2026-12-02-signature-documenso.md` pour le choix, la valeur juridique (signature **simple**)
et les limites.

## Mode par défaut : dry_run
Sans configuration, `SIGNATURE_MODE=dry_run` : le fournisseur simulé n'envoie **aucun e-mail**. Tout le cycle
(préparer, approuver, envoyer, webhook, archive) est testable hors-ligne : `pytest briques/signature`.

## Passer en réel (sur le HP)
1. `cp .env.example .env` puis remplir les secrets (`openssl rand -base64 32` pour chacun) et le SMTP.
2. **Certificat de signature** (Documenso n'en fournit pas ; sans lui toute signature échoue) :
   ```bash
   openssl req -x509 -newkey rsa:4096 -keyout key.pem -out cert.pem -days 730 -nodes -subj "/CN=Workplace Signature"
   openssl pkcs12 -export -out cert.p12 -inkey key.pem -in cert.pem -passout pass:VOTRE_PHRASE
   sudo install -D -o 1001 -g 1001 -m 400 cert.p12 /opt/documenso/cert.p12
   ```
   (auto-signé = suffisant pour sceller ; un certificat d'une autorité reconnue donne plus de crédit.)
3. `docker compose up -d`, ouvrir `http://<hôte>:6291`, créer le compte admin (inscription publique désactivée :
   `NEXT_PUBLIC_DISABLE_SIGNUP=true`, à lever le temps de créer le premier compte si besoin).
4. Dans Documenso : créer un **jeton d'API d'équipe** (`api_…`) → `DOCUMENSO_API_TOKEN` du `.env` racine.
5. Dans Documenso : **Team settings > Webhooks** → URL `http://signature:6290/webhook/documenso` (nom de service Docker : Documenso refuse les adresses privées sauf
   hôte listé dans `NEXT_PRIVATE_WEBHOOK_SSRF_BYPASS_HOSTS`, déjà réglé à `signature` dans le compose), événements
   (OPENED, COMPLETED, REJECTED, CANCELLED, EXPIRED), secret = `DOCUMENSO_WEBHOOK_SECRET`.
6. `SIGNATURE_MODE=reel`, recréer le wrapper, puis un envoi de test à une adresse que vous contrôlez.
