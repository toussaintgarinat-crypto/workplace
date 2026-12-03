# Brique `signature` — Documenso (2026-12-02)

**Statut** : v0.1.0 codée et testée hors-ligne (fournisseur simulé + adaptateur Documenso sur transport simulé).
**Non prouvé** : le conteneur Documenso réel et un parcours de signature de bout en bout (Docker + SMTP + certificat).

## Origine
La couche d'intentions (S259) a listé « Faire signer un document » comme **manque**. Premier passage du
mécanisme manque → candidats open source → validation → intégration.

## Candidats comparés (sources : blogs comparatifs + docs officielles, à recouper)
| Projet | Licence | Poids | API |
|---|---|---|---|
| **Documenso** (choisi) | AGPL-3.0 | PostgreSQL requis, ≥ 2 Go RAM | REST v2 + webhooks + jetons, documentés |
| DocuSeal | AGPL-3.0 | léger (~512 Mo annoncé) | sources contradictoires : API peut exiger une licence Pro en auto-hébergé |
| OpenSign | AGPL-3.0 | conteneur unique | peu documentée dans ce qui a été lu |

Choix validé par l'utilisateur. **AGPL-3.0** : Documenso est utilisé **non modifié**, par son API, en usage
interne ; aucun fork. Toute modification de son code déclencherait l'obligation de publier les sources.

## Décisions
- Brique `signature` (6290) = **wrapper** FastAPI + Documenso (UI 6291) + PostgreSQL dédié, modèle `briques/peertube/`.
  Le wrapper est la seule porte vers Documenso ; le jeton d'API ne sort jamais du wrapper.
- Image épinglée `documenso/documenso:v2.22.0` (tag vérifié sur Docker Hub), `postgres:15.10`.
- Interface `SignatureProvider` + `ProviderSimule` (défaut) ; réel = `SIGNATURE_MODE=reel` **et** jeton **et** URL.
- Approbation : `signature_envoyer` porte `sensibilite: donnees` (le document part chez des tiers) → approbation
  Telegram du Cœur ; défense en profondeur dans la brique (`confirme=true` + état + empreinte du PDF inchangée).
- Cycle `draft → pending_approval → sending → sent → viewed → signed | declined | expired | cancelled | failed`,
  transition atomique (compare-and-set) = pas de double envoi.
- Webhook : Documenso envoie un **secret partagé en clair** (`X-Documenso-Secret`), sans HMAC ni horodatage ni
  protection contre le rejeu → comparaison à temps constant, refus (503) si aucun secret configuré, dédoublonnage
  par empreinte du corps, aucune régression d'état.
- Mémoire : `memoire_retenir` best-effort, souvenir minimal masqué.

## Valeur juridique (eIDAS)
Signature électronique **simple** (preuve = journal d'audit Documenso + PDF scellé par le certificat). **Pas
qualifiée** : un outil auto-hébergé ne l'est pas ; les actes qui l'exigent nécessitent un prestataire de confiance
qualifié. La brique l'indique dans chaque réponse (`niveau_eidas`, `avertissement_eidas`).

## Limites connues / à vérifier sur instance réelle
1. **Téléchargement du PDF signé** : endpoint `GET /api/v2/envelope/item/{id}/download` trouvé dans le guide de
   migration, mais **format de réponse non vérifié** (binaire ? URL ? base64 ?). L'adaptateur n'archive que si la
   réponse commence par `%PDF`, sinon échoue franchement.
2. **Certificat d'achèvement** (audit log) : aucune page lue ne le décrit ; non récupéré par la brique.
3. **Champs de signature** : positions en % de la dernière page (convention lue dans la doc) ; schéma exact à valider.
4. **Webhook** : se crée **dans l'interface Documenso** (équipe > Webhooks), pas par API : étape manuelle.
5. **Certificat .p12** : Documenso n'en fournit pas ; sans lui, toutes les signatures échouent (voir README).
6. **SMTP** requis, sinon aucun e-mail de signature ne part.
7. Le document arrive en **base64** (`pdf_base64`) : adapté aux appels programmatiques (Forge, workflows, autres
   briques), peu pratique pour un LLM seul. Un chargement par id d'une autre brique (export, courrier) est une suite.
8. Archive des PDF : volume local (sha256 vérifié) ; stockage objet chiffré = décision ouverte (comme `courrier-recommande`).

## Preuve live obtenue (2026-12-02, HP)
VM 103 passée en CPU `host` (Documenso exige AVX). Parcours réel : préparer → envoyer (SMTP Gmail) → e-mail reçu →
signature → webhook `DOCUMENT_COMPLETED` (200) → statut `signed` → PDF signé archivé (sceau `/Sig`, 3 pages dont
le certificat d'achèvement), le téléchargement binaire fonctionne. Les limites 1 et 3 ci-dessus sont donc levées ;
la 2 aussi (le certificat est dans le PDF). Piège trouvé : garde anti-SSRF des webhooks de Documenso →
`NEXT_PRIVATE_WEBHOOK_SSRF_BYPASS_HOSTS=signature`. Signataire externe (URL publique HTTPS) : non prouvé.

### Chaîne Cœur → approbation Telegram → brique prouvée (2026-12-03, HP)
Appel direct des outils par le Cœur (sans modèle) : `signature_preparer` → `signature_envoyer` → demande
d'approbation Telegram (niveau `donnees`) → ✅ de l'utilisateur → envoi réel, statut `sent`.
Deux pièges trouvés :
1. **Identité** : sans contexte utilisateur la demande est créée pour « perso », qui n'a aucun approbateur
   Telegram → aucune notification (fail closed). Un appel hors chat doit poser `contexte_tenant.definir_contexte`.
2. **Bug `confirme`** : `_appel_dynamique` retirait `confirme` avant l'appel ; la brique (défense en profondeur)
   répondait 403 sur un envoi approuvé. Corrigé (commit 2f2b915) : `confirme=true` est transmis aux briques dont
   le manifeste déclare ce paramètre (signature, courrier-recommande).
L'assistant (modèle gratuit de secours, 429/408) n'appelait pas l'outil et affirmait à tort « attestation prête » :
problème de modèle, pas de branchement.

## Preuve live différée (ancien régime, conservé pour mémoire)
Sur le HP : créer `briques/signature/.env`, générer le `.p12`, `docker compose up -d`, créer le compte admin et le
jeton d'API, créer le webhook, passer `SIGNATURE_MODE=reel`, puis un envoi réel de test à une adresse du propriétaire.
