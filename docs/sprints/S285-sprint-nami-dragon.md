# Sprint Nami Dragon (S285) — instance Canet-en-Roussillon + payer au retrait

## Objectif
Un restaurant RÉEL tourne sur le HP dans une instance **autonome**, et le jour venu son déménagement
vers un VPS se fait en quelques commandes. Les clients commandent à emporter **sans compte**.

## Livré
- **Payer au retrait** (réglage « Livraison/emporter », désactivé par défaut) : à emporter uniquement,
  sans rail carte. La commande part en cuisine, `moyen='retrait'`, `paye_le` vide ; elle devient payée
  quand le restaurateur la passe en « terminée » (remise au client). La livraison exige toujours un
  paiement en ligne. En `RESTAURANT_ENV=prod` sans rail ET sans cette option, la vente reste refusée.
- **`briques/restaurant/deploy/`** : `docker-compose.yml` (instance + Caddy HTTPS en profil `https`),
  `instance.env.example`, `instance.sh` (init, up, etat, logs, stop, sauvegarder, exporter, importer).
  Tout vit dans ce dossier : `instance.env` (secrets) + `data/` (base SQLite). Aucune dépendance au
  `.env` racine ni au réseau du HP.

## Sur le HP (état au 2026-12-07)
Instance `nami-dragon` : `~/workplace/briques/restaurant/deploy`, port **6011**, v0.33.0, base vide.
Le lab `workplace_restaurant` (6010) reste séparé.

## Déménager vers un VPS
1. HP : `cd deploy && ./instance.sh exporter` → `export-*.tar.gz` (base + secrets).
2. `scp` le paquet + cloner le repo sur le VPS (Docker requis).
3. VPS : `cd briques/restaurant/deploy && ./instance.sh importer export-*.tar.gz`.
4. Éditer `instance.env` : `RESTAURANT_PUBLIC_URL=https://<domaine>`, `CORS_ORIGINS`, `DOMAINE=<domaine>`,
   `BIND=127.0.0.1` (le DNS du domaine doit déjà pointer sur le VPS).
5. `./instance.sh up` puis `./instance.sh etat`. Les QR imprimés changent (nouvelle URL) : les réimprimer.
Répétition faite sur le HP (compte créé, exporté, importé, connexion OK avec les mêmes données).

## À prévoir avant l'ouverture réelle
- URL publique stable (domaine + tunnel nommé, ou VPS) — un tunnel « rapide » change d'URL.
- Mail (MAIL_URL) pour alertes/codes fidélité ; sauvegarde régulière (`./instance.sh sauvegarder` en cron).
- Avis comptable sur l'encaissement (S283) ; CGV/mentions ; commandes non payées d'avance = risque de
  fausses commandes (téléphone obligatoire + limite par IP déjà en place).
