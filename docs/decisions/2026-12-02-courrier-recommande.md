# Brique `courrier-recommande` — décisions (2026-12-02)

**Statut** : v0.1.0 codée + testée hors-ligne (mode simulé). Aucun envoi réel possible.

## Décisions
- **Brique autonome** (port 6280), pas dans Forge ni dans `core/` : découverte par le Cœur via `manifest.json`.
- **Prestataire visé : La Poste** (API « Lettre recommandée », offre Solutions Business). Pas de doc publique : elle est
  fournie après contrat avec une clé d'accès. `ProviderLaPoste` est un squelette qui **échoue franchement**
  (`NotImplementedError`) ; il sera écrit à réception de la doc. Produit visé : lettre recommandée *en ligne*
  (imprimée + AR papier), pas la LReL 100 % numérique.
- **Interface** `RegisteredMailProvider` (`prepare_preview`, `send_letter`, `get_status`, `handle_webhook`) ;
  `ProviderSimule` par défaut. Réel = `COURRIER_MODE=prod` **et** `LAPOSTE_API_KEY` (jamais de détection silencieuse).
- **Approbation** : `courrier_envoyer` porte `sensibilite: destructif` → le Cœur exige l'approbation Telegram. Défense en
  profondeur dans la brique : `confirme=true` + état `pending_approval` + empreinte du PDF inchangée depuis l'aperçu.
- **Cycle** `draft → pending_approval → sending → sent | failed`, suivi postal séparé
  `printed → in_transit → delivered | returned` (pas de régression). Transition atomique (compare-and-set) = pas de double envoi.
- **Mémoire** : `memoire_retenir` (souvenir minimal masqué, best-effort). Jamais de PDF dans `memoire`.
- **Archive** : v1 volume local avec sha256 vérifié à la lecture. **Décision ouverte** : stockage objet chiffré
  (motif `briques/livraison/client_executeur.py`) — l'interface `archive.deposer/lire` est étroite pour le brancher.

## Reste à faire
1. Contrat La Poste Solutions Business → doc API → `ProviderLaPoste` + essais sandbox (hors-ligne impossible).
2. Format réel de signature/charge du webhook La Poste (le simulé utilise HMAC-SHA256 en `X-Signature`, hypothèse).
3. Tarif réel (estimation actuelle indicative) et valeur légale à confirmer avec La Poste.
4. Stockage objet des preuves ; rétention RGPD des adresses.
5. Preuve Docker/WeasyPrint réelle (régime différé) ; intégration Cœur de bout en bout (approbation Telegram).
