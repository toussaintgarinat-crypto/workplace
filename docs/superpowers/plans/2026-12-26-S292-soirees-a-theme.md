# S292 Soirées à thème — plan de réalisation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** faire jouer les tables d'un restaurant entre elles (blind test, quiz, thème), une réponse par table ou chacun pour soi.

**Architecture:** quatre modules neufs dans `briques/restaurant` (domaine, stockage, IA, routes montées comme `hygiene_api`), même base SQLite, diffusion par le `diffuseur` existant. Les clients jouent sous `/t/{code}/…`, déjà ouvert par le tunnel : rien à changer côté Cloudflare.

**Tech Stack:** FastAPI, SQLite (stdlib), pages HTML sans framework, Gateway LLM.

**Spec:** `docs/superpowers/specs/2026-12-26-S292-soirees-a-theme-design.md`

## Global Constraints
- Modes : `"table"` | `"individuel"`. Toujours 4 choix, `bonne` = 0..3. 1 point par bonne réponse, ex æquo gardés.
- `bonne` et `reference` ne figurent dans **aucune** réponse publique avant la révélation ; `reference` jamais.
- Une seule soirée `en_cours` par restaurant ; rien n'avance seul.
- Tout chemin client commence par `/t/{code}`. Préparation et animation exigent une connexion (patron ; serveur : lecture et animation seulement).
- Textes FR/EN. Conservation 12 mois. 10 questions demandées à l'IA par défaut.
- Blind test : rappeler « Une soirée à thème se déclare à la SACEM, à part de la musique d'ambiance. » Aucun logo ni visuel de marque.
- Version `manifest.json` : `0.35.0`.
- Tests : `bash scripts/tests_briques.sh restaurant` depuis la racine (vert au départ). Commandes `git` et tests depuis la racine.

## Review Focus
1. Deux personnes (patron et serveur) appuient sur « suivante » : une seule question avance (tâche 2).
2. L'IA met la bonne réponse toujours en premier, ou renvoie des choix en double : mélange et rejet (tâche 3).
3. La table clôture son addition en pleine soirée : scores et surnom conservés (tâche 2).
4. Soirée oubliée ouverte : considérée terminée après 12 h, une autre peut être lancée (tâche 1).
5. Deux joueurs « Sam » : « Sam 2 », et un joueur ne peut pas répondre à la place d'un autre (tâche 2).

## Fichiers
| Fichier | Rôle |
|---|---|
| `soiree_domaine.py` | validation d'une question, classement |
| `soiree_stockage.py` | tables `soirees`, `soiree_questions`, `soiree_participants`, `soiree_reponses` (utilise `stockage._conn`) |
| `soiree_ia.py` | paquet de questions par thème |
| `soiree_api.py` | routes personnel et joueurs |
| `soiree.html` | préparation et animation |
| `soiree_joueur.js` | écran de jeu dans `client.html` |
| `soiree_ecran.html` | grand écran |
| `test_soirees_theme.py` | tests |

---

### Task 1: Domaine et stockage

**Files:** Create `soiree_domaine.py`, `soiree_stockage.py`, `test_soirees_theme.py` (dans `briques/restaurant/`).

**Interfaces — Produces:**
- `soiree_domaine.question_propre(o: dict, blindtest: bool) -> dict | None` → `{texte, choix: list[str] (4, non vides, distincts sans casse), bonne: int, reference: str}` ; `None` si invalide, ou si `blindtest` sans `reference`. Textes bornés (question 300, choix 120, référence 200).
- `soiree_domaine.classement(participants: list[dict], reponses: list[dict]) -> list[dict]` → `[{id, nom, table_numero, score, rang}]`.
- `soiree_stockage`, toutes cloisonnées par `restaurant_id` :
  `creer(rid, titre, theme, mode, blindtest: bool) -> dict` · `lister(rid) -> list[dict]` · `lire(rid, sid) -> dict | None` (avec `questions`) · `remplacer_questions(rid, sid, questions: list[dict]) -> bool` (False si pas `brouillon`) · `supprimer(rid, sid) -> bool` · `en_cours(rid) -> dict | None` · `derniere_terminee(rid, minutes=30) -> dict | None`
- Champs d'une soirée : `id, titre, theme, mode, blindtest, statut ("brouillon"|"en_cours"|"terminee"), phase ("salle"|"ouverte"|"revelee"), question_no (0 en salle), lancee_le, terminee_le, cree_le`.

- [ ] **Step 1: tests**
```python
def test_question_propre():
    ok = {"texte": "Quel film ?", "choix": ["A", "B", "C", "D"], "bonne": 2}
    assert d.question_propre(ok, False)["bonne"] == 2
    assert d.question_propre({**ok, "choix": ["A", "a", "C", "D"]}, False) is None
    assert d.question_propre({**ok, "choix": ["A", "B", "C"]}, False) is None
    assert d.question_propre({**ok, "bonne": 4}, False) is None
    assert d.question_propre(ok, True) is None            # blind test sans référence

def test_classement_ex_aequo():
    p = [{"id": i, "nom": i, "table_numero": "1"} for i in ("a", "b", "c")]
    r = [{"participant_id": "a", "correcte": 1}, {"participant_id": "b", "correcte": 1},
         {"participant_id": "c", "correcte": 0}]
    assert [(x["id"], x["score"], x["rang"]) for x in d.classement(p, r)] == [("a",1,1), ("b",1,1), ("c",0,3)]

def test_soiree_oubliee_et_purge():
    # en_cours avec lancee_le = il y a 13 h  -> en_cours(rid) is None et statut "terminee"
    # terminee_le = il y a 366 j             -> absente de lister(rid)
```
(le troisième test recule les dates par `UPDATE` SQL via `stockage._conn()` et porte ces deux assertions).
- [ ] **Step 2:** lancer les tests → échec (modules absents).
- [ ] **Step 3:** implémenter. Schéma créé par `CREATE TABLE IF NOT EXISTS` ; index unique partiel `ON soirees(restaurant_id) WHERE statut='en_cours'` ; participant `UNIQUE(soiree_id, cle)` ; réponse `UNIQUE(participant_id, question_no)`. Expiration 12 h et purge 365 j faites à la lecture.
- [ ] **Step 4:** tests verts. **Step 5:** commit `feat(restaurant): socle des soirées à thème (S292)`.

---

### Task 2: Routes personnel et joueurs

**Files:** Create `soiree_api.py` · Modify `main.py` (montage près de `hygiene_api`), `domaine.py:250-258`, `soiree_stockage.py`, `test_soirees_theme.py`.

**Interfaces — Consumes:** tâche 1 ; `compte_actuel`, `_exige_resto`, `_table_par_code`, `_exige_adhesion`, `_limiter_vente`, `_cle_convive`, `stockage.convives_badges`, `stockage.nom_session_courant`, `auth._signer`, `diffuseur`.

**Produces:** `soiree_api.creer_routeur(...)` (dépendances injectées, comme `hygiene_api`) et :

| Route (personnel, préfixe `/restaurants/{restaurant_id}`) | Effet |
|---|---|
| `GET /soirees`, `GET /soirees/{sid}` | liste ; détail avec `bonne`, `reference`, `nb_reponses`, `classement` |
| `POST /soirees` `{titre, theme, mode, blindtest}` | créer (patron) |
| `PUT /soirees/{sid}/questions` `{questions}` | remplacer (patron) ; 409 hors brouillon, 422 si une question invalide |
| `DELETE /soirees/{sid}` | patron |
| `POST /soirees/{sid}/lancer` | 409 sans question ou si une autre est en cours |
| `POST /soirees/{sid}/suivante` `{question_no}` | ouvre `question_no+1` ; 409 si `question_no` n'est plus le courant ; après la dernière → `terminee` |
| `POST /soirees/{sid}/reveler` `{question_no}` | ferme, note `correcte`, `phase="revelee"` |
| `POST /soirees/{sid}/terminer` | clôt |

| Route (joueurs) | Effet |
|---|---|
| `GET /t/{code}/soiree` (`X-Joueur`) | `{soiree: null \| {id, titre, mode, statut, phase, question_no, total, question: {texte, choix} \| null, bonne (si révélée), moi: {rejoint, nom, choix, score}, classement (si révélée ou terminée)}}` |
| `POST /t/{code}/soiree/rejoindre` `{nom}` (`X-Table-Session`, `X-Badge-Convive`) | mode individuel : `{joueur: "j.<pid>.<signature>", nom}` |
| `POST /t/{code}/soiree/repondre` `{question_no, choix}` | upsert ; 409 si fermée ou autre numéro |

Règles : en mode table, le participant a `cle=table_id`, l'adhésion est exigée à chaque réponse, son nom est le dernier surnom non vide de la tablée, sinon `Table {numero}`. En mode individuel, l'adhésion est exigée pour rejoindre ; ensuite seul `X-Joueur` (signature sur `soiree_id` + `pid`) compte, 401 sinon. Nom réservé par un badge sans la clé → 409 ; nom déjà pris dans la soirée → suffixe. Un `X-Joueur` valide qui rejoint à nouveau garde son participant. Soirée terminée visible 30 min. `_limiter_vente(request, "soiree", 200)` sur `rejoindre` (toute la salle partage l'IP).

Droits `serveur` à ajouter : `GET /soirees`, `GET /soirees/[^/]+`, `POST /soirees/[^/]+/(lancer|suivante|reveler|terminer)`.

Diffuser `{"type": "soiree"}` sur `canal_carte(rid)` à lancer, suivante, reveler, terminer (pas à chaque réponse).

- [ ] **Step 1: tests** (réutiliser les aides `_resto`, `_h`, `_table` de `test_soiree.py`) :
  - `test_partie_mode_table` : deux tables, 2 questions ; la dernière réponse avant révélation compte ; scores 2 et 0 ; `nom` = surnom puis inchangé après clôture d'addition.
  - `test_rien_ne_fuit_avant_revelation` : en phase ouverte, `"bonne"`, `"reference"` et la valeur de la référence absents de `r.text` de `GET /t/{code}/soiree` ; après révélation `bonne` présent, référence toujours absente.
  - `test_double_appui_suivante` : deux `POST suivante {question_no: 0}` → 200 puis 409, `question_no == 1`.
  - `test_reponse_apres_revelation_409`.
  - `test_individuel_noms_et_jetons` : deux « Sam » → « Sam 2 » ; jeton altéré → 401 ; nom badgé sans clé → 409.
  - `test_pin_requis` : sans `X-Table-Session` → 403 (rejoindre ; répondre en mode table) ; joueur déjà inscrit répond après clôture de sa table.
  - `test_droits` : serveur lance et avance (200), ne crée pas (403) ; cuisinier 403 ; autre restaurant 404.
  - `test_une_seule_en_cours` : second `lancer` → 409.
- [ ] **Step 2:** échec (404). **Step 3:** implémenter. **Step 4:** toute la brique verte. **Step 5:** commit `feat(restaurant): jouer une soirée (S292)`.

---

### Task 3: Questions proposées par l'IA

**Files:** Create `soiree_ia.py` · Modify `soiree_api.py`, `test_soirees_theme.py`.

**Interfaces:** `async soiree_ia.proposer(theme: str, blindtest: bool, nombre: int = 10) -> dict` → `{questions: list, note: str}` ; réutilise `carte_ia._completer` et `carte_ia._extraire_json_liste`, puis `question_propre`. Route patron `POST /restaurants/{rid}/soirees/{sid}/proposer {nombre}` → renvoie la proposition, **n'enregistre rien** ; `nombre` borné 1..30.

- [ ] **Step 1: tests** (`monkeypatch` de `carte_ia._completer`) :
  - 20 questions rendues avec `bonne: 0` → après `proposer`, `choix[bonne]` est toujours la réponse d'origine et les positions ne sont pas toutes 0 (`random.seed(1)`).
  - une entrée à choix en double et une sans référence (blind test) sont écartées.
  - Gateway en échec ou texte sans JSON → `questions == []` et `note` non vide (200, pas 500).
- [ ] **Step 2-4:** échec → implémenter (mélange des choix en suivant `bonne` ; consigne : langue française, faits sûrs, aucune parole de chanson citée) → vert. **Step 5:** commit `feat(restaurant): questions de soirée proposées par l'IA (S292)`.

---

### Task 4: Les trois écrans

**Files:** Create `soiree.html`, `soiree_joueur.js`, `soiree_ecran.html` · Modify `main.py` (routes `GET /soirees` page, `GET /t/{code}/soiree.js`, `GET /t/{code}/ecran`), `client.html` (bandeau, `onmessage` : branche `m.type==='soiree'` avant le repli), `back_office.html` (onglet « Soirées » qui ouvre la page), `salle.html` (lien), `test_soirees_theme.py`.

**Interfaces — Consumes:** les routes des tâches 2 et 3.

- `soiree.html?resto=` : connexion comme `salle.html` (patron `resto_session` ou équipe `resto_equipe`). Patron : créer, proposer, corriger, ajouter, supprimer, enregistrer, rappel SACEM si blind test. Tous : lancer, question suivante, révéler, terminer, référence du morceau en gros, compteur de réponses (relecture toutes les 2 s), lien « Grand écran » vers `/t/{code d'une table}/ecran`.
- `soiree_joueur.js` : bandeau « Soirée en cours » ; rejoindre avec l'avertissement « Ce nom sera visible de toute la salle. » (mode individuel, prérempli avec `conviveCourant`) ; 4 boutons ; résultat et classement ; jeton dans `localStorage['soiree_joueur_'+soiree.id]` ; relecture sur événement et toutes les 10 s ; la carte et la commande restent utilisables.
- `soiree_ecran.html` : lit `GET /t/{code}/soiree` sans jeton ; question, choix, réponse, classement, en grand.

- [ ] **Step 1: test** `test_pages_servies` : les trois routes répondent 200 (`.js` en `application/javascript`).
- [ ] **Step 2-3:** échec → écrire les pages (FR/EN, échappement `esc` sur tout texte saisi ou généré).
- [ ] **Step 4:** tests verts, puis preuve navigateur (skill `playwright-skill`, instance locale) du scénario « Réussite » de la spec : deux tables, trois téléphones, grand écran, les deux modes, captures, console sans erreur ; un titre contenant `<img src=x onerror=alert(1)>` s'affiche en texte.
- [ ] **Step 5:** commit `feat(restaurant): écrans de soirée (S292)`.

---

### Task 5: Assistant, version, déploiement

**Files:** Modify `manifest.json`, `soiree_api.py`, `README.md`, `test_soirees_theme.py`.

Pilotage par l'assistant (règle du projet) : routes `/service/restaurants/{restaurant_id}/soirees…` (gardes `service_garde` + `resoudre_compte_resto`) et capacités `restaurant_soiree_lister`, `…_creer`, `…_proposer` (enregistre directement dans le brouillon), `…_lancer`, `…_suivante`, `…_reveler`, `…_terminer` ; `action: true` sauf `lister`. `suivante`/`reveler` lisent le numéro courant côté serveur.

- [ ] **Step 1: test** `test_capacites_soiree` : chaque capacité `restaurant_soiree_*` du manifeste pointe une route réelle de `main.app` ; `version == "0.35.0"`.
- [ ] **Step 2-4:** échec → implémenter, section README → vert.
- [ ] **Step 5:** commit, fusion sur `main`, push, déploiement HP de `:6010` et de Nami `:6011` (skill `hpworkplace`, piège : construire sur le Mac puis `docker save | ssh` si le build échoue).
- [ ] **Step 6:** preuve sur le HP : version 0.35.0, une soirée courte jouée via `https://table.yourownpro.com/t/{code}/soiree`, puis supprimée.
