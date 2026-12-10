# Route LLM « prospects » — analyse des demandes reçues par le site YOP (2026-12-10)

**Demande** : qu'un LLM transforme la demande libre d'un prospect (formulaire du site `yop`) en dossier
structuré (réponses du questionnaire d'App Builder, briques suggérées, questions de cadrage), puis que
Workplace prenne le dossier en charge. Fournisseur pour l'instant : **OpenRouter**, **réglable**.
**Décision** (cette étape = la route Gateway uniquement ; aucun appelant n'existe encore) :
- Deux alias stables dans `briques/gateway/litellm_config.yaml` : `prospects/analyse`
  (`openrouter/openai/gpt-4o-mini`) et `prospects/secours` (`openrouter/anthropic/claude-haiku-4-5`),
  repli déclaré dans `router_settings.fallbacks`.
- **Politique de données sur chaque modèle, repli compris** : `extra_body.provider.data_collection: deny`.
  Jamais de `gratuit/*`, `free/*`, `kilo/*` sur cette route. Si OpenRouter n'a aucun fournisseur conforme,
  on échoue (dossier laissé à la main) au lieu de relâcher la politique.
- **Réglable** : changer de fournisseur = modifier la ligne `model:` d'un alias, ou pointer
  `PROSPECTS_LLM_MODEL` (côté appelant) vers un autre alias (`go/…`, `anthropic-direct/…`).
- Garde-fous testés hors-ligne : `tests/test_gateway_config_s239.py` (route déclarée, jamais gratuite,
  politique sur chaque modèle). Le test « le Cœur n'a aucun repli » est conservé, élargi à cette route.
**Pourquoi OpenRouter et pas OpenCode Go** : Go est « hors cascade, abonnement en pause » (décision
2026-10-05) et son usage prévu est celui d'agents de code ; à reconsidérer après réponse de leur support.
**Non prouvé** : aucun appel réel n'a été passé (pas de clé utilisée) ; la disponibilité d'un fournisseur
conforme à `data_collection: deny` pour ces deux modèles est à vérifier au premier essai.
**À faire ensuite** : (1) redémarrer la Gateway et tester un appel ; (2) la tâche d'analyse (retrait du
nom/e-mail/société avant envoi, sortie JSON validée contre le schéma, pas d'analyse si le prospect a coché
« Confidentielle / Réglementée ») ; (3) mention RGPD du site à mettre à jour (fournisseur d'IA tiers).
