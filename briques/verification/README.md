# Brique `verification` (port 6300)

Service autonome de **double vérification par code à usage unique**, pour le Cœur et toute solution.

| Appel | Rôle |
|---|---|
| `POST /verifications/demander` `{canal: email\|sms, destinataire, objet, reference?, duree_s?, essais_max?}` | génère un code à 6 chiffres, l'envoie, renvoie `{id, destinataire masqué, expire_a…}` — **jamais le code** |
| `POST /verifications/{id}/verifier` `{code}` | `{ok, raison, restants}` ; usage unique, essais limités |
| `GET /verifications/{id}` | statut (sans code) |

- **Sécurité** : code stocké en HMAC (poivre), comparaison à temps constant, jamais journalisé ; chiffres ASCII
  seulement ; cadence limitée (`VERIFICATION_DELAI_MIN_S`=30, `VERIFICATION_MAX_PAR_HEURE`=5 par destinataire) ;
  liste blanche optionnelle ; isolation par clé d'API (`VERIFICATION_API_KEYS`).
- **Aucune capacité d'assistant** (manifeste `capacites: []`) : le LLM ne doit pas pouvoir faire envoyer des codes
  à des tiers. Appelée par le Cœur et les solutions, pas par le modèle.
- **Modes** : `dry_run` (défaut, rien n'est envoyé) / `reel` (exige le canal configuré).
- **Canaux** : e-mail (SMTP `VERIFICATION_SMTP_*`) ; SMS via la brique `telephonie` (`TELEPHONIE_URL`, `VERIFICATION_SMS_DE`,
  un fournisseur SMS réel configuré dans `telephonie`, sinon simulé là-bas).
- Nouveau canal = une fonction dans `canaux.py` (voix, push…).

Tests : `pytest briques/verification` (17, hors-ligne). **Non prouvé en réel** : envoi SMTP/SMS effectif.
Suite prévue : le Cœur (`approbations_mail.py`, S261) appellera cette brique au lieu d'envoyer lui-même l'e-mail.
