# Brique `prospects` (port 6310)

Du formulaire du site au **dossier de cadrage** : la demande libre d'un prospect est analysée par un LLM
(route Gateway `prospects/analyse`) et devient un dossier structuré que l'humain relit.

```
site YOP (D1) ──GET /api/dossiers──► POST /synchroniser ──► anonymisation ──► LLM ──► validation stricte
                                                                                         │
            questions de cadrage + brouillon d'e-mail  ◄── dossier (déclaré / déduit / inconnu)
                                                                                         │
                                            POST /dossiers/{id}/valider  (acompte OU décision humaine)
```

## Garanties (toutes testées hors-ligne : `python3 -m pytest briques/prospects`)
- **Aucune donnée personnelle ne part au LLM** : e-mails, téléphones, adresses web, IBAN, nom et société sont retirés.
  Le nom et la société ne servent qu'à l'anonymisation et ne sont **jamais stockés** ici (ils restent dans D1).
- **« Confidentielle / Réglementée » ne part jamais à un LLM** : le dossier est marqué `manuel`.
- **Le texte du prospect est une donnée, pas une consigne** : balisé `<demande>`, balise fermante neutralisée, et la
  sortie du modèle est **validée champ par champ** (valeurs d'énumération exactes, longueurs bornées).
- **Le modèle ne devine pas** : un champ non établi est `inconnu` et devient une question de cadrage (6 au plus).
- **Jamais de modèle gratuit** (`gratuit/*`, `free/*`, `kilo/*`, `:free`) : refusé dans le code, pas seulement la config.
- **Panne du LLM ≠ demande perdue** : le dossier passe en `a_traiter_a_la_main`.
- **Rien n'est construit ni envoyé ici.** `valide` est une porte explicite ; l'assistant n'a **aucune capacité** sur cette brique.

## Statuts
`analyse` · `manuel` (confidentiel / vide) · `a_traiter_a_la_main` (LLM en panne) · `valide` (acompte ou décision humaine).

## Configuration (`.env` racine — jamais dans `docker-compose.yml`, piège « env shadow »)
| Variable | Rôle |
|---|---|
| `PROSPECTS_LLM_MODEL` | alias Gateway (défaut `prospects/analyse`) — **réglable** : voir `litellm_config.yaml` |
| `GATEWAY_URL` / `GATEWAY_KEY` | Gateway Workplace |
| `YOP_URL` / `YOP_TOKEN` | site à interroger (le token = `WORKPLACE_TOKEN` du Worker) |
| `PROSPECTS_API_KEYS` | clés d'API (vide = ouvert : à poser en prod) |

## Questionnaire
`questionnaire.json` est une **copie** générée depuis App Builder (`node scripts/exporter-questionnaire.js`).
Quand le questionnaire d'App Builder change, régénérer puis recopier ici.

## À faire / non prouvé
- Aucun appel réel à la Gateway n'a été passé (voir l'ADR `2026-12-10-route-llm-prospects.md`).
- Le site (`yop`) doit exposer `GET /api/dossiers` et la mise à jour de la mention RGPD ; sans cela `/synchroniser` renvoie 503.
- Pas de tâche planifiée pour l'instant : `/synchroniser` se déclenche à la main.
