# Code des actions destructives envoyé par e-mail (S261, 2026-12-03)

**Constat** : le message Telegram renvoyait à un code « affiché dans l'app » (`GET /approbations/en_attente`),
mais aucun écran ne l'affiche → les actions destructives étaient impossibles à valider.

**Décision (demande du propriétaire)** : le code à 6 chiffres part **par e-mail**, comme une double vérification.
- Cœur : `approbations_mail.py` envoie le code à `APPROBATION_MAIL_DEST` (config serveur, jamais l'assistant),
  depuis un compte SMTP dédié `APPROBATION_SMTP_*`. Appelé par `approbations_canal.notifier` (création + relance).
- Telegram ne reçoit jamais le code, seulement `code_par_mail` (bool) : le bot dit « code reçu par e-mail », ou
  « n'a pas pu être envoyé » (fail closed).
- Le code n'est jamais journalisé ; l'adresse ne peut pas être injectée (résumé réduit à une ligne).
- Limite : si l'assistant pouvait lire cette boîte (brique `mail`), il lirait le code — il ne peut cependant pas le
  saisir dans Telegram à la place de l'humain. Utiliser une adresse/un expéditeur que la brique `mail` ne lit pas.
- `GET /approbations/en_attente` expose toujours le code (inchangé).
**Preuve réelle (2026-12-03, HP)** : action destructive de test `courrier_envoyer` → e-mail du code reçu → ✅ Telegram →
code saisi → journal `creee, saisie_code_armee, approuvee (telegram+code), executee (reprise)` ; l'échec final est
attendu (brique `courrier-recommande` non démarrée sur le HP, id bidon). Déployé : images Cœur/connexion reconstruites sur
le Mac (piège DNS du HP), `.env` HP : `APPROBATION_MAIL_DEST/SMTP_USER/SMTP_PASSWORD` (sauvegarde `.env.avant-s261`),
retour arrière : images `core-core:avant-s261`, `workplace/connexion:avant-s261`.
