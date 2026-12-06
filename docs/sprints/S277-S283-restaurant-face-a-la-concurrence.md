# Épopée S277 → S283 — Restaurant : combler l'écart face à Sunday / Zenchef / Uber Eats

> Origine : comparatif concurrents du 2026-12-06 (Sunday, Zelty, Zenchef, Uber Eats, Deliveroo, NF525).
> Position retenue : **complément de la caisse** (paiement à table + commande en ligne), pas une caisse
> certifiée. Les prix concurrents viennent de blogs/comparatifs, pas de grilles officielles.
> Brique : `briques/restaurant` (6010) + rail `briques/paiements` (6020). Régime habituel : coder + tester
> local, déployer HP avec accord, preuve LIVE.

Ordre = priorité. Chaque sprint est livrable seul.

## S277 — Preuve navigateur + fin de S275 (prérequis de tout le reste)
- Test Playwright du Payment Element (carte 4242…) : vente à distance + paiement à table sur le HP, qui sert de labo de tests (resto « 27 Vin Cep't »).
- **Abandon de vente** : `POST /r/{rid}/vente/suivi/{code}/abandonner` → annule le PaymentIntent, rend le stock tout de suite (aujourd'hui : attente de 15 min).
- **Remboursement partiel** au rail (`POST /paiements/{id}/rembourser {montant}`) pour solder l'écart `[S275]` actuellement seulement loggé.
- **Alerte restaurateur** : paiement « en attente » depuis > N min (Telegram/back-office).
- **DoD** : captures LIVE des 2 parcours ; tests abandon + remboursement partiel ; alerte vue.

## S277b — Délai de retrait selon la charge (demande utilisateur 2026-12-06)
- FAIT (code) : délai dynamique = charge des postes (sur place + ventes) + commande demandée ; réglages `min_par_plat`, `cuisiniers`.
- Reste (suite possible) : temps de préparation **par plat** (aujourd'hui moyenne par portion), écran back-office pour régler ces 2 valeurs, bouton « charge élevée / pause emporter » automatique au-delà d'un seuil.

## S278 — Transparence des frais (argument commercial n°1)
- Pourboire **jamais présélectionné** (garde-fou testé : défaut 0, aucun montant pré-coché).
- Aucun frais ajouté côté client ; le client voit « total = addition (+ pourboire choisi) ».
- Back-office : écran « Mes frais » (commission plateforme + frais Stripe estimés par paiement et par mois).
- **DoD** : test de non-présélection ; export CSV des frais du mois ; texte fr/en.

## S279 — Réservation avec empreinte de carte anti no-show (face à Zenchef)
- Brique : réservations (créneau, couverts, capacité par service, délai d'annulation).
- Empreinte de carte via Stripe **SetupIntent** (pas de débit) ; pénalité no-show optionnelle (débit hors-session, configurable par resto, plafonnée).
- Rappel SMS/e-mail avant le créneau (réutiliser telephonie/mail), annulation en un lien.
- Liaison au plan de salle (S276) : table proposée à l'arrivée.
- **DoD** : réservation + empreinte en test Stripe ; no-show débité ; annulation dans le délai sans frais ; tests capacité.
- **À valider** : mentions légales/CGV de la pénalité no-show.

## S280 — Fidélité + fichier client rendu au restaurateur
- Identifiant client léger (téléphone, vérifié par SMS) + consentement RGPD explicite (déjà prévu côté avis).
- Points/tampons par visite, récompense configurable, écran après paiement (comme Sunday).
- Historique client, export du fichier client par le restaurateur (argument vs 25–30 % des plateformes qui gardent les clients).
- **DoD** : points crédités sur paiement réel confirmé (jamais avant S275 `paye`) ; export ; suppression RGPD à la demande.

## S281 — Intégration aux caisses existantes (face à Sunday)
- API publique signée : la caisse **pousse une addition** vers le QR de table et **reçoit** le statut payé (webhook sortant signé).
- Connecteur pilote d'abord Zelty/Lightspeed en lecture de spec ; démarrer par un format générique (JSON documenté) + page d'intégration.
- Clés API par restaurant, journal des appels, idempotence.
- **DoD** : exemple de caisse simulée de bout en bout ; doc OpenAPI ; test d'idempotence/rejeu.
- **À valider** : accès sandbox réel chez l'éditeur de caisse visé (dépend du premier client).

## S282 — Avis Google après paiement
- Après un paiement confirmé et une bonne note interne (≥ 4/5), proposer le lien d'avis Google ; note basse → retour privé au restaurateur.
- **Attention** : ne pas filtrer/décourager les avis négatifs de façon trompeuse (règles Google + droit de la consommation) — proposer le lien à tous, avec retour privé en option.
- **DoD** : lien configurable par resto ; test des deux branches ; texte validé.

## S283 — Conformité fiscale + passage en prod (jalon, pas du code seul)
- **Consultation expert-comptable/juriste** (loi de finances 2026, attestation éditeur / NF525) : trancher si le paiement par QR sans caisse intégrée est concerné. Résultat consigné dans `docs/decisions/`.
- Si concerné : attestation individuelle de l'éditeur (modèle BOI-LETTRE-000242), journal inaltérable des encaissements.
- Prod Stripe : activation compte live (action utilisateur), clés live, webhook live, onboarding Connect live, décision de responsabilité litiges/remboursements, pilote avec 1 restaurant.
- Infra : **la prod client va sur un VPS dédié, le HP reste le labo de tests** (décision 2026-12-06). Prévoir : déploiement du couple restaurant+paiements sur VPS (compose + `.env` propre, clés Stripe live uniquement là), domaine/HTTPS public stable (plus de tunnel cloudflared jetable), webhook Stripe live pointant vers le VPS, sauvegarde et supervision du VPS, procédure de promotion HP (test) → VPS (prod). Aucune clé live ni donnée client sur le HP.
- **DoD** : décision fiscale écrite ; VPS en service ; 1 paiement live réel de bout en bout sur le VPS ; runbook d'incident.

## Hors périmètre (volontairement)
- Remplacer la caisse (certification complète NF525/LNE).
- Marketplace de livraison avec flotte de livreurs (le modèle Uber Eats/Deliveroo) : on reste sur « commande directe à commission basse ».

## Tarification cible (hypothèse à valider avec les coûts réels)
- Emporter/livraison : commission faible. Paiement à table : abonnement ~29 €/mois + commission faible.
- Réservation et fidélité : options payantes séparées. Les marges dépendent des frais Stripe réels : à chiffrer en S283.
