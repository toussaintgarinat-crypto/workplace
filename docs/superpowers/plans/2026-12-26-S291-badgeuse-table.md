# S291 Badgeuse à table — plan de réalisation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Un profil réutilisable reconnu à la table, qui sert au « qui doit quoi » et à la fidélité.

**Architecture:** Nouvelle brique `briques/badgeuse` (identité et passages). Le restaurant l'appelle de serveur à serveur ; le téléphone ne parle qu'au restaurant.

**Tech Stack:** Python 3.12, FastAPI, SQLite, httpx, pages HTML sans framework.

**Spec:** `docs/superpowers/specs/2026-12-26-S291-badgeuse-table-design.md`

## Global Constraints
- Le badge n'est jamais obligatoire pour commander.
- Badgeuse absente ou en panne : la page de table marche comme aujourd'hui.
- Code à 6 chiffres, 10 min, 5 essais, consentement horodaté.
- Passages effacés après 12 mois (365 jours).
- Une application ne voit que les passages de ses propres lieux.
- Fidélité : accord par restaurant, points seulement sur paiement carte confirmé (règle inchangée).
- Textes d'interface en FR et EN.
- Vérifier la doc FastAPI/httpx via Context7 avant d'écrire.

## Review Focus
- Badgeuse éteinte ou lente : commande et addition inchangées, attente ≤ 3 s (tâche 2).
- Un appareil a tapé « Sam » puis badge « Sam » : pas de « Sam 2 » contre soi-même (tâche 2).
- Table clôturée puis nouvelle tablée : aucun convive hérité de la session précédente (tâche 2).
- Deux badges au même code ou code rejoué : un seul succès (tâche 1).
- E-mail non envoyé (mail simulé ou en panne) : erreur claire, aucun profil créé (tâche 1).

---

### Task 1: Brique badgeuse

**Files:**
- Create: `briques/badgeuse/{main.py,stockage.py,conftest.py,test_badgeuse.py,requirements.txt,Dockerfile,docker-compose.yml,manifest.json,.dockerignore}` (modèle : `briques/restaurant`)

**Interfaces — Produces:**
- Port 6260 (vérifier libre), `GET /sante`.
- `X-API-Key` pris dans `BADGEUSE_KEYS="restaurant:<clé>,…"` ; le nom avant `:` est l'application. Vide → 503. Fausse clé → 401.
- `POST /api/codes {email, nom, accepte}` → 202 `{envoye:true}` ; `accepte` faux → 409 ; e-mail invalide ou nom vide → 422 ; envoi impossible ou simulé → 503.
- `POST /api/codes/verifier {email, code}` → `{badge, profil:{id,nom,email}}` ; faux/expiré → 403.
- En-tête `X-Badge` (inconnu → 401) pour : `GET /api/moi` → `{profil}` ; `POST /api/passages {lieu, repere}` → `{profil}` ; `GET /api/moi/passages` → `{passages:[{lieu,repere,le}]}` (application appelante seule) ; `DELETE /api/badge` (révoque ce téléphone) ; `DELETE /api/moi` (efface profil, badges, passages).
- Env : `BADGEUSE_DB=/data/badgeuse.db`, `BADGEUSE_SECRET` (hachage des codes), `MAIL_URL`, `MAIL_API_KEY` ou `MAIL_KEY` (même appel que `restaurant/rappels.py:envoyer_mail`).

- [ ] **Step 1: tests** (mail remplacé par un faux qui capture le texte), dans `test_badgeuse.py` :
  - `test_inscription_puis_badge` : 202 → code capturé → vérifier → `GET /api/moi` rend nom et e-mail.
  - `test_code_rejoue_refuse` : deuxième vérification du même code → 403.
  - `test_cinq_essais` : 5 faux codes puis le bon → 403.
  - `test_mail_simule_503_sans_profil` : envoi ≠ envoyé → 503, aucune ligne profil.
  - `test_nom_change_seulement_apres_verification` : nouveau code avec un autre nom, non vérifié → ancien nom.
  - `test_cloisonnement` : passage par l'appli A, `GET /api/moi/passages` avec la clé B → `[]`.
  - `test_purge_365_jours` : passage daté de 366 j → absent après un nouveau passage.
  - `test_effacement` : après `DELETE /api/moi`, le badge → 401, zéro passage en base.
  - `test_sans_cles_503`.
- [ ] **Step 2:** `cd briques/badgeuse && python3.11 -m pytest -q` → échoue (modules absents).
- [ ] **Step 3:** implémenter. Tables `profils(id,email UNIQUE,nom,consentement_le,cree_le)`, `codes(email PK,nom,code_hash,expire_le,essais)`, `badges(jeton_hash PK,profil_id,cree_le)`, `passages(id,profil_id,application,lieu,repere,le)`. Jeton `secrets.token_urlsafe(32)`, stocké haché. Limite : 3 codes par e-mail par 10 min → 429.
- [ ] **Step 4:** même commande → PASS.
- [ ] **Step 5:** commit `feat(badgeuse): brique identité et passages`.

### Task 2: Relais côté restaurant

**Files:**
- Create: `briques/restaurant/badge.py`, `briques/restaurant/test_badge.py`
- Modify: `briques/restaurant/main.py` (près des routes `/t/{code}`, l.1288+), `briques/restaurant/stockage.py`

**Interfaces — Consumes:** API de la tâche 1.
**Produces:**
- `badge.py` : `configure()->bool` (env `BADGEUSE_URL`, `BADGEUSE_API_KEY`), `demander_code`, `verifier`, `passage(badge, lieu, repere)`, `effacer_badge` ; délai 3 s ; panne → `BadgeIndisponible`, refus → `BadgeRefus(statut, detail)`.
- `stockage.badge_convive(table_id, profil_id, nom, miens: list[str]) -> str` : table `badges_table(table_id, session_id, profil_id, convive)`, clé primaire les trois premiers ; même profil → même nom ; nom pris par un autre (badge ou commande de la session, hors `miens`) → « Sam 2 ».
- `stockage.fid_lier_badge(restaurant_id, email, nom, creer: bool) -> str | None` : id du client fidélité e-mail vérifié ; `creer=True` l'insère avec `consentement_le`.
- `GET /t/{code}/badge` → `{disponible:bool, fidelite:bool}`
- `POST /t/{code}/badge/code {email, nom, accepte}` → 202
- `POST /t/{code}/badge/verifier {email, code}` → `{badge}`
- `POST /t/{code}/badge/passage {miens, accepte_fidelite}` + `X-Badge` + `X-Table-Session` → `{convive, fidelite_jeton|null}` ; `lieu` = id du restaurant, `repere` = nom de la table.
- `DELETE /t/{code}/badge` + `X-Badge`.

`passage` exige `_exige_adhesion` ; `code` et `verifier` passent par `_limiter_vente`. `fidelite_jeton` = `auth.creer_jeton_fidelite(id)` seulement si le programme est actif et (compte existant ou `accepte_fidelite`).

- [ ] **Step 1: tests** (badgeuse simulée par monkeypatch de `badge.*`) :
  - `test_sans_badgeuse_indisponible` : `disponible` faux, commande par prénom toujours 200.
  - `test_badgeuse_en_panne_503` : `verifier` lève → 503, `/t/{code}` reste 200.
  - `test_passage_rend_le_surnom` ; `test_meme_surnom_suffixe` (« Sam », « Sam 2 ») ; `test_miens_pas_de_suffixe` ; `test_nouvelle_session_repart_de_zero`.
  - `test_passage_exige_adhesion` : table démarrée sans jeton → même refus que la commande.
  - `test_fidelite_seulement_avec_accord` : sans accord → `null` et aucun client ; avec → jeton valide sur `/r/{rid}/fidelite/moi` ; visite suivante sans accord → jeton rendu.
- [ ] **Step 2:** `cd briques/restaurant && python3.11 -m pytest -q test_badge.py` → FAIL.
- [ ] **Step 3:** implémenter.
- [ ] **Step 4:** `python3.11 -m pytest -q` (toute la brique) → PASS.
- [ ] **Step 5:** commit `feat(restaurant): badge à la table`.

### Task 3: Écrans (page client et salle)

**Files:**
- Modify: `briques/restaurant/client.html` (convives l.268-290, `ajouterConvive` l.521, fidélité l.713), `briques/restaurant/salle.html` (`detail()`)

**Interfaces — Consumes:** routes de la tâche 2 ; `GET /restaurants/{rid}/tables/{tid}/addition` (existant).

- [ ] **Step 1:** client : si `disponible`, proposer « J'ai un badge / en créer un » (prénom, e-mail, case de consentement, code) sans bloquer la page. Jeton badge en `localStorage['badge_jeton']`. Reconnu : passage automatique après adhésion, convive rendu placé en tête et courant ; 401 → jeton oublié. Fidélité active et pas encore liée : case « cumuler mes points ici ». `fidelite_jeton` rangé sous la clé `CLE` de `fidelite.html` (l.38-42). Lien « oublier ce téléphone ».
- [ ] **Step 2:** salle : au clic sur une table occupée, liste « convive · commandé · payé · reste » depuis la route addition ; noms échappés par `esc`.
- [ ] **Step 3:** essai Playwright (script en scratchpad, badgeuse et restaurant locaux, faux serveur mail qui répond `{envoye:true}`) : deux contextes à la même table, l'un badge, l'autre tape un prénom, les deux commandent ; la salle montre les deux ; rechargement du premier → reconnu sans saisie ; badgeuse arrêtée → commande toujours possible. Captures relues.
- [ ] **Step 4:** commit `feat(restaurant): écrans badge et qui doit quoi`.

### Task 4: Mise en service sur le HP

**Files:**
- Modify: `briques/restaurant/manifest.json`, `main.py` (version 0.34.0), README des deux briques ; `.env` racine du HP (hors git)

- [ ] **Step 1:** version, documentation ; `python3.11 -m pytest -q` dans les deux briques → PASS ; commit ; push sur main.
- [ ] **Step 2:** HP : ajouter `BADGEUSE_KEYS`, `BADGEUSE_API_KEY`, `BADGEUSE_URL=http://host.docker.internal:6260`, `BADGEUSE_SECRET` (générés, jamais affichés) ; `git pull --ff-only` ; `docker compose up -d --build` dans les deux briques (construction impossible par DNS → construire sur le Mac, voir mémoire).
- [ ] **Step 3:** `curl :6260/sante` et `:6010/sante` → 200 ; inscription réelle avec un e-mail de l'utilisateur.
- [ ] **Step 4:** ajouter la brique à l'inventaire de sauvegarde (`~/s236-tools` sur le HP) et vérifier que `badgeuse_data` y figure.

- [ ] **Step 5:** instance Nami Dragon (:6011) : clé propre (`BADGEUSE_KEYS=restaurant:…,nami:…`), `BADGEUSE_URL` et `BADGEUSE_API_KEY` dans `briques/restaurant/deploy/instance.env` du HP (et `instance.env.example`), puis `./instance.sh up` ; `:6011/sante` → 200. Sa clé d'application distincte garde ses passages séparés de ceux des autres restaurants.
