# S287 — Le mail d'une entreprise

**Goal:** Dans YOPⁿ (web et Telegram), ne voir et ne traiter que les mails adressés à son adresse, et répondre depuis elle. Réception inchangée (Cloudflare → Gmail), envoi par Resend (SMTP).

**Décidé avec l'utilisateur:** redirection gardée ; envoi gratuit ; rien ne part sans accord.

## Constraints
- En-tête `X-Adresse` = vue cadrée. Liste blanche dans la brique : toute autre route est refusée (403).
- Adresses permises : `MAIL_ADRESSES_PRO` seulement. Envoi : `smtp.resend.com:465`, utilisateur `resend`, `RESEND_API_KEY`. Jamais d'envoi « simulé » ni de repli sur Gmail pour une adresse pro.
- Un message « de l'entreprise » = l'adresse exacte figure dans To ou Cc.
- La synchro cherche aussi ces adresses au-delà des 50 derniers mails.
- Une réponse à un mail pro part de l'adresse pro, même depuis « Général ».
- L'adresse d'une entreprise se règle sur le web (session), jamais par l'assistant.

## Review Focus
- Identifiant d'un mail personnel donné à une action depuis YOPⁿ : 404.
- Brouillon personnel envoyé depuis YOPⁿ : 404.
- Clé Resend absente : erreur claire, brouillon non marqué envoyé.
- Entreprise sans adresse : mail fermé comme avant.
- Adresse proche (`xcontact@…`, `contact@…​.evil`) : pas prise pour la pro.

## Tasks
1. Brique `mail` : destinataires, synchro, vue cadrée, envoi par identité (`test_entreprise.py`).
2. Cœur : réglage `mail`, outils ouverts, en-tête, proxy `/mail-app/e/{id}/`, consignes, écran.
