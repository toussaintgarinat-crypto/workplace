# S286 Franchise en base de TVA — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Suivre le CA face aux seuils de franchise de TVA dans Forge, bloquer les factures fausses et guider la bascule.

**Architecture:** Un paquet `app/tva/` : calcul pur (sans base), puis un service qui lit et écrit, puis un routeur. La facturation existante passe en `Decimal`/`NUMERIC` et appelle une seule règle de validation.

**Tech Stack:** FastAPI, SQLAlchemy 2 async, Postgres, pytest (`asyncio_mode=auto`), React (Vite).

**Spec:** `docs/superpowers/specs/2026-12-24-S286-franchise-tva-design.md`

## Global Constraints
- Code dans `briques/forge/forge/core/` (chemins ci-dessous relatifs à ce dossier, sauf mention).
- Aucun calcul monétaire en `float` : `Decimal`, arrondi `ROUND_HALF_UP` au centime ; l'API renvoie des nombres JSON.
- Seuils dans `app/tva/seuils_tva.json` (pas `app/config/`, qui heurterait le module `app/config.py`) ; clé = année d'effet, avec `source`.
- 2026 : services 37500 / 41250 ; ventes 85000 / 93500.
- Mention : `TVA non applicable, article 293 B du CGI`.
- Numéro de TVA : `^FR[0-9A-Z]{2}\d{9}$`, les 9 derniers chiffres = SIREN.
- Migrations idempotentes dans `scripts/init_db.py` (pas d'Alembic).
- Une structure dont le SIREN n'a pas activé le module garde le comportement actuel.
- `tva_journal` : aucune route de modification ni de suppression.
- Tests unitaires : `.venv_s227/bin/pytest <fichier> -q`. Tests sur base réelle : marqueur `integration` de `tests/s241_outils.py`, lancés par `scripts/en_docker.sh python -m pytest -p no:cacheprovider -q` (dans les tâches, « `scripts/en_docker.sh` PASS » désigne cette commande).
- Commits sur la branche `s286-franchise-tva`, un par tâche, terminés par `Co-Authored-By: Claude Sonnet 5.6 <noreply@anthropic.com>`.

## Review Focus
1. Contournement de la validation : `PATCH` de `brouillon` directement à `payée`, ou `PATCH` de `type`/`totalTtc` → refusé ou passé par la règle (tâche 5).
2. Double clic sur « Payée » ou encaissement supérieur au reste dû → pas de double recette, 422 (tâche 4).
3. `Decimal` qui fuit dans les stats, les relances (SQLite) ou le PDF → aucune `TypeError`, montants exacts au-delà de 100 000 € (tâche 1).
4. Vieilles données : `lignes` illisible, quantité en chaîne, `date_paiement` vide → la migration finit et liste les cas (tâches 1 et 3).
5. Facture sans structure, structure sans SIRET, deux structures du même SIREN → module inactif sans erreur ; cumul additionné (tâche 4).

---

### Task 1: Montants exacts

**Files:** Create `app/tva/__init__.py`, `app/tva/argent.py`, `app/tva/migration.py`, `tests/test_tva_argent.py` · Modify `app/models/generated.py` (FacturesDocs), `app/routers/facturation.py`, `app/serde.py`, `app/relances.py`, `app/routers/relances.py`, `app/facture_pdf.py`, `scripts/init_db.py`

**Interfaces — Produces:**
- `argent.dec(x) -> Decimal` (accepte `None`→0, `str`, `int`, `float` via `str`)
- `argent.au_centime(d: Decimal) -> Decimal`
- `argent.totaux(lignes: list[dict], taux_defaut) -> tuple[Decimal, Decimal, Decimal]` (HT, TVA, TTC ; TVA arrondie **par taux**)
- `migration.migrer_montants(conn) -> list[dict]` (`{"numero", "ancien_ttc", "nouveau_ttc", "statut"}` pour chaque écart)

- [ ] Test (échec attendu : module absent)
```python
from decimal import Decimal as D
from app.tva import argent

def test_tva_arrondie_par_taux():
    l = [{"quantite": 1, "prixUnitaire": 0.07, "tva": 20}] * 3
    assert argent.totaux(l, 20) == (D("0.21"), D("0.04"), D("0.25"))

def test_grands_montants_exacts_et_chaines():
    assert argent.totaux([{"quantite": "1", "prixUnitaire": "123456.78", "tva": 20}], 20) \
        == (D("123456.78"), D("24691.36"), D("148148.14"))
```
  Ajouter : `serde.facture_doc` rend `totalTtc == 148148.14` à partir d'un `Decimal` ; `list_docs` additionne des `Decimal` ; `_candidat`/`_journaliser` de `app/relances.py` acceptent un total `Decimal`.
- [ ] Implémenter ; `_calc_totaux` et `_round2` remplacés par `argent.totaux`. Colonnes `total_ht/tva/ttc` → `Numeric(14,2)`, `tva_taux` → `Numeric(5,2)`. `float(...)` uniquement aux sorties JSON/SQLite (ne plus passer les montants par `serde.real`, qui tronque à 7 chiffres).
- [ ] `migrer_montants` : ne fait rien si la colonne est déjà `numeric` ; sinon `ALTER COLUMN ... TYPE numeric USING round(col::text::numeric, 2)`, recalcule depuis `lignes` les brouillons, **liste sans corriger** les écarts des factures non brouillon et les `lignes` illisibles. Appelée par `appliquer_schema`, écarts journalisés par `log.warning`.
- [ ] Test `integration` : colonnes remises en `REAL`, une facture brouillon et une envoyée avec total faux, deux passages de `appliquer_schema` → brouillon corrigé, envoyée listée et intacte.
- [ ] `pytest tests/test_tva_argent.py tests/test_facture_pdf.py tests/test_emetteur_s266.py -q` PASS, puis commit `forge : montants de facturation en décimales exactes`.

### Task 2: Seuils et calcul pur

**Files:** Create `app/tva/seuils_tva.json`, `app/tva/calcul.py`, `tests/test_tva_calcul.py`

**Interfaces — Produces** (`calcul.py`, sans accès base) :
```python
@dataclass(frozen=True) class Seuils: base_services: Decimal; base_ventes: Decimal; majore_services: Decimal; majore_ventes: Decimal
@dataclass(frozen=True) class Recette: jour: date; montant: Decimal; nature: str   # "services" | "ventes" ; montant HT
def seuils_annee(annee: int) -> tuple[Seuils, bool]          # bool False = année sans entrée (dernière connue)
def seuils_applicables(annee: int, debut: date) -> Seuils    # proratisés si annee == debut.year
def cumul(recettes, annee) -> tuple[Decimal, Decimal]        # (total, part services)
def ratio_base(recettes, annee, debut, nature: str) -> Decimal   # nature: services|ventes|mixte ; mixte = max des deux
def alertes(recettes, annee, debut, nature) -> list[str]     # parmi "base_80","base_90","base_100","majore"
def date_tva_due(recettes, debut, nature) -> date | None
def etat(statut: str, date_effet: date | None, option: bool, recettes, debut, nature, jour: date) -> str
def regime(date_prestation: date, date_effet: date | None, date_due: date | None) -> str  # "tva" | "franchise" | "bloque"
```
`etat` renvoie `FRANCHISE_BASE`, `ALERTE_SEUIL`, `TRANSITION_MANUELLE` ou `ASSUJETTI_TVA`. `regime` : `tva` si `date_effet` et prestation ≥ effet ; sinon `bloque` si `date_due` et prestation ≥ `date_due` ; sinon `franchise`.

- [ ] Tests (échec attendu)
```python
from datetime import date; from decimal import Decimal as D
from app.tva import calcul as c
DEB = date(2027, 3, 3)
def r(j, m, n="services"): return c.Recette(j, D(m), n)

def test_prorata_annee_de_creation():
    s = c.seuils_applicables(2027, DEB)
    assert (s.base_services, s.majore_services) == (D("31232.88"), D("34356.16"))
    assert (s.base_ventes, s.majore_ventes) == (D("70794.52"), D("77873.97"))
    assert c.seuils_applicables(2028, DEB).base_services == D("37500")

def test_majore_strict_tva_le_jour_meme():
    egal = [r(date(2027,6,1), "34356.16")]
    assert c.date_tva_due(egal, DEB, "services") is None
    assert c.date_tva_due(egal + [r(date(2027,7,2), "0.01")], DEB, "services") == date(2027,7,2)

def test_base_depassee_tva_au_1er_janvier():
    assert c.date_tva_due([r(date(2027,6,1), "32000")], DEB, "services") == date(2028,1,1)

def test_changement_d_annee_remet_le_cumul_a_zero():
    rs = [r(date(2028,12,31), "30000"), r(date(2029,1,1), "100")]
    assert c.cumul(rs, 2029) == (D("100"), D("100"))

def test_alertes_et_mixte():
    assert c.alertes([r(date(2027,5,1), "25400")], 2027, DEB, "services") == ["base_80"]
    rs = [r(date(2028,5,1), "38000"), r(date(2028,5,2), "1000", "ventes")]
    assert "base_100" in c.alertes(rs, 2028, DEB, "mixte")

def test_prestation_anterieure_au_depassement():
    assert c.regime(date(2027,7,1), None, date(2027,7,2)) == "franchise"
    assert c.regime(date(2027,7,2), None, date(2027,7,2)) == "bloque"
    assert c.regime(date(2027,7,3), date(2027,7,2), date(2027,7,2)) == "tva"
```
  Plus `test_etats` : les quatre états, `option=True` sans `date_effet` → `TRANSITION_MANUELLE`.
- [ ] Implémenter. `date_tva_due` : parcourir les années à partir de `debut.year` ; dans l'année, première date (recettes triées) où total > majoré ventes ou services > majoré services (selon `nature`) ; sinon, si l'année finit au-dessus d'une base, 1er janvier suivant.
- [ ] PASS, commit `forge : calcul des seuils de franchise TVA`.

### Task 3: Tables et reprise

**Files:** Create `app/models/tva.py`, `tests/test_tva_schema.py` · Modify `app/models/__init__.py`, `app/models/generated.py`, `app/tva/migration.py`, `scripts/init_db.py`, `app/serde.py`

**Interfaces — Produces:**
- `Encaissements(id, user_id, facture_id: UUID|None FK ON DELETE RESTRICT, siren, jour: Date, montant_ttc: Numeric(14,2), montant_ht: Numeric(14,2), nature, moyen, note, created_at)`
- `TvaReglages(siren PK, proprietaire PK, forme: "micro"|"ei_reel"|"societe", forme_depuis: Date|None, debut_activite: Date, nature, rattachement: "BIC"|"BNC"|"mixte", statut: "franchise"|"assujetti", option_demandee: bool, date_effet: Date|None, numero_tva, email_alerte)`
- `TvaJournal(id, siren, proprietaire, jour: DateTime, auteur, evenement, cle, ancien, nouveau, cumul: Numeric(14,2))`, unique `(siren, proprietaire, cle)` quand `cle` non nulle
- Colonnes `factures_docs` : `date_prestation TEXT`, `nature_operation TEXT`, `regime_tva TEXT`, `mention_tva TEXT`, `emetteur_fige JSONB` (exposées par `serde.facture_doc` en camelCase)
- `migration.reprendre_encaissements(conn) -> list[str]` (numéros `payée` sans `date_paiement`, non repris)

- [ ] Test `integration` : deux passages → une seule ligne d'encaissement par facture `payée` datée ; la facture sans date est renvoyée ; une suppression de facture encaissée échoue (FK).
- [ ] Implémenter : tables par `create_all`, colonnes par `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, reprise par `INSERT ... WHERE NOT EXISTS`. Le SIREN de reprise vient de la structure du pôle ; sans SIREN, `siren = ''`.
- [ ] PASS, commit `forge : tables encaissements, réglages et journal TVA`.

### Task 4: Service — cumul, encaissements, journal

**Files:** Create `app/tva/service.py`, `tests/test_tva_service.py` (tout `integration`) · Modify `app/delegation.py`

**Interfaces — Consumes:** tâches 1-3. **Produces:**
- `delegation.groupe(uid: str) -> set[str]` (uid, ses comptes partagés et ceux qui le désignent)
- `service.siren_de_pole(pole_id) -> str | None`
- `service.reglage(siren, proprietaires) -> TvaReglages | None`
- `service.recettes(reg) -> list[calcul.Recette]`
- `service.suivi(reg, jour, auteur) -> dict` (`etat, annee, cumul, cumul_services, seuils, seuils_verifies, ratio, alertes, date_tva_due, factures_a_rectifier, factures_a_risque`) ; journalise et notifie
- `service.encaisser(siren, proprietaire, facture_id|None, jour, montant_ttc, nature, moyen, note, auteur) -> Encaissements`
- `service.solder(doc, jour, auteur)` (encaisse le reste dû, sans effet si nul) ; `service.reste_du(s, doc) -> Decimal` ; `service.supprimer_encaissement(id, auteur)`
- `service.journaliser(reg, evenement, ancien, nouveau, cumul, auteur, cle=None)`

Règles de `recettes` : services → chaque encaissement à sa date. Ventes → encaissements antérieurs à `date_prestation` à leur date, le reste du HT d'une facture validée à `date_prestation`. Recette hors facture → sa date. HT partiel = `au_centime(montant × HT / TTC)`, le solde prend `HT − déjà pris`.

- [ ] Tests (échec attendu), chacun avec ses assertions :
  - `test_partiels_et_solde` : facture TTC 100.00 / HT 83.33, trois encaissements 33.33, 33.33, 33.34 → somme HT `83.33`, statut `payée` au troisième, `envoyée` avant.
  - `test_trop_percu_refuse_et_solder_idempotent` : 100.01 → `HTTPException 422` ; `solder` deux fois → une ligne.
  - `test_brouillon_et_impaye_exclus` puis `test_vente_comptee_a_la_livraison`.
  - `test_deux_structures_meme_siren_additionnees` ; `siren_de_pole` d'une structure sans SIRET → `None`.
  - `test_alerte_journalisee_et_mail_une_seule_fois` : deux `suivi` → un évènement `cle="2027:base_80"`, un appel à `email.send` (monkeypatch) ; un SMTP en échec ne lève pas.
  - `test_suppression_journalisee`.
- [ ] Implémenter. Verrou `SELECT ... FOR UPDATE` sur la facture dans `encaisser`. Le changement des seuils d'une année se détecte par `cle=f"{annee}:seuils:{valeurs}"`. `factures_a_rectifier` : factures validées `regime_tva="franchise"` avec `date_prestation >= date_tva_due`. `factures_a_risque` : brouillons qui, ajoutés au cumul, créeraient une alerte nouvelle.
- [ ] `scripts/en_docker.sh` PASS, commit `forge : encaissements, cumul et journal TVA`.

### Task 5: Validation, verrou et mentions

**Files:** Create `app/tva/validation.py`, `tests/test_tva_validation.py` · Modify `app/routers/facturation.py`, `app/routers/relances.py`, `app/facture_pdf.py`, `app/emetteur.py`

**Interfaces — Produces:**
- `validation.valider(doc, reg, jour: date) -> None` : mute `doc` (`regime_tva`, `mention_tva`, `date_prestation`, `nature_operation`, `date_emission` si vides) ou lève `HTTPException(409, <raison>)`
- `validation.appliquer(s, doc, nouveau_statut: str, auteur) -> None` : sans effet si devis, module inactif, déjà validée, ou statut `brouillon`/`annulée`
- `DocBody.datePrestation`, `DocBody.natureOperation`

Refus : `regime == "bloque"` ; `franchise` avec une ligne à TVA > 0 ; `tva` sans numéro valide ; `tva` avec toutes les lignes à 0.

- [ ] Tests unitaires de `valider` (les quatre refus, franchise → mention 293 B, mention figée) ; tests `integration` HTTP sur `PATCH statut`, `POST /facturation/{id}/envoyer`, devis transformé puis envoyé : sans numéro de TVA après dépassement → 409 sur les trois.
- [ ] Tests du verrou (module actif, facture validée) : `PATCH lignes|totalTtc|type|tvaTaux|datePrestation` → 409 ; `DELETE` → 409 ; module inactif → comportement actuel.
- [ ] Test PDF : facture validée en franchise, puis réglage passé `assujetti` → le HTML contient encore `article 293 B` ; une facture validée en TVA ne le contient pas, même si l'émetteur a un `mention_tva` libre.
- [ ] Test identité figée : facture validée, puis fiche émetteur changée (raison sociale et SIRET d'une société) → PDF et relance portent l'ancienne identité ; module inactif : même résultat ; un brouillon suit la fiche courante.
- [ ] `appliquer` copie `emetteur_de_pole` dans `emetteur_fige` à la validation de **toute** facture rattachée à une structure ; PDF, envoi et relances le préfèrent à la fiche. `siren_de_pole` ne sert qu'aux documents non figés : une facture validée reste comptée sur son SIREN d'origine.
- [ ] Implémenter. `PATCH` recalcule toujours les totaux côté serveur et ignore ceux reçus. `statut: "payée"` appelle `appliquer` puis `service.solder`. `envoyer` valide **avant** d'envoyer l'e-mail ; le pied d'e-mail et le PDF prennent `doc.mention_tva` quand il est renseigné.
- [ ] PASS, commit `forge : validation TVA des factures et mentions figées`.

### Task 6: Routeur TVA et bascule

**Files:** Create `app/routers/tva.py`, `tests/test_tva_routeur.py` · Modify `app/main.py`

**Interfaces — Produces** (sous `/api`, authentifié, structure désignée par `ventureId` ; 404 si non visible, 409 sans SIRET) :

| Route | Corps / effet |
|---|---|
| `GET /tva/suivi?ventureId=` | `{actif: false}` ou `suivi` + `actif: true` |
| `PUT /tva/reglage` | `ventureId, forme, formeDepuis, debutActivite, nature, rattachement, optionDemandee` ; active le module |
| `POST /tva/simuler` | `ventureId, montantHt, jour, factureId?` → `{etat, cumul, alertes, franchise: {...}, tva: {...}}`, aucune écriture |
| `POST /tva/bascule` | `ventureId, numeroTva, dateEffet, checklist: {demande_sie, numero_recu, date_verifiee, rectifications_relues}, confirmation: true` |
| `POST /tva/retour-franchise` | `ventureId, confirmation: true` |
| `GET/POST/DELETE /tva/encaissements` | liste, ajout (avec ou sans `factureId`), suppression |
| `GET /tva/journal?ventureId=` | lecture seule |

- [ ] Tests `integration` : bascule avec une case à faux, sans confirmation, ou numéro d'un autre SIREN → 422 et aucun changement ; bascule valide → `ASSUJETTI_TVA`, journal avec ancien, nouveau, cumul ; retour possible avant toute facture avec TVA, 409 ensuite ; `simuler` ne change aucun compte de lignes ; `PATCH`/`DELETE /tva/journal` → 404/405 ; structure d'un autre compte → 404.
- [ ] Implémenter ; `PUT /tva/reglage` enregistre `user.email` dans `email_alerte` et journalise chaque changement ; il ne peut pas mettre `statut`.
- [ ] PASS, commit `forge : routes de suivi et de bascule TVA`.

### Task 7: Relances sur le reste dû

**Files:** Modify `app/relances.py` · Test `tests/test_tva_relances.py`

- [ ] Test : `_candidat(doc, jour, reste=Decimal("40.00"))` → `montant_ttc == 40.0` ; `reste=0` → `None`.
- [ ] Implémenter `_candidat(doc, today, reste: Decimal | None = None)` ; `apercu` et `executer` passent `service.reste_du`.
- [ ] PASS, commit `forge : relances sur le reste dû`.

### Task 8: Écran

**Files (relatifs à `briques/forge/forge/frontend/src/views/FacturationView/`):** Create `TvaSuivi.jsx`, `Encaissements.jsx` · Modify `index.jsx`, `Facturation.module.css`

- [ ] `TvaSuivi({ structures })` : bandeau de la maquette de la spec (état, année, jours, jauge, majoré), alertes, « seuils à vérifier », factures à rectifier ou à risque, activation (début d'activité, forme, nature, rattachement), « Simuler », assistant de bascule (checklist, numéro, date, case de confirmation), journal.
- [ ] `Encaissements({ doc, onChange })` : reste dû, liste, ajout partiel, suppression.
- [ ] `index.jsx` : `req` lit `detail` en plus de `error` ; erreurs de `changerStatut`/`supprimer` affichées ; champs « date de prestation / livraison » et « nature » ; en franchise, TVA des nouvelles lignes à 0.
- [ ] Vérifier : `npm run build` dans `frontend/` réussit, puis parcours navigateur (skill `playwright-skill`) : activer → facture → paiement partiel → simulation → bascule. Commit `forge : écran de suivi TVA`.

### Task 9: Assistant et documentation

**Files (relatifs à `briques/forge/`):** Modify `gestion.py`, `manifest.json` (généré), `test_gestion_s265.py` · Modify `docs/superpowers/specs/2026-12-24-S286-franchise-tva-design.md` (chemin du fichier de seuils)

- [ ] Test : `forge_tva_suivi` (lecture, `action` faux), `forge_tva_simuler` (sans gate), `forge_tva_encaissement_ajouter` (`sensibilite: donnees`) présents ; aucune capacité dont le chemin contient `bascule` ou `retour`.
- [ ] Ajouter les trois `Spec`, puis `python gestion.py` ; `pytest test_gestion_s265.py -q` PASS.
- [ ] Toute la suite : `.venv_s227/bin/pytest -q` (core) et `scripts/en_docker.sh` PASS. Commit `forge : suivi TVA pour l'assistant`.

Déploiement sur le HP : **hors plan**, sur accord explicite, après sauvegarde de la base Forge (la migration des montants modifie les données).
