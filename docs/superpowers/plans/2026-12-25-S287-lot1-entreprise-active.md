# S287 lot 1 — Verrou d'entreprise, boutons web, gestion courante, agenda

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sur le web, une conversation appartient à une entreprise et l'assistant n'y lit et n'écrit que ses données.

**Architecture:** Le Cœur attache l'entreprise au fil, filtre et contrôle les outils, injecte l'identifiant, et l'envoie à l'adaptateur Forge dans `X-Entreprise`. L'adaptateur vérifie chaque route et refuse ce qui n'est pas déclaré. L'agenda est un calendrier par entreprise, contrôlé par le Cœur.

**Tech Stack:** FastAPI, httpx, pytest, SQLAlchemy 2 async (core Forge), HTML/JS de `core/dashboard.html`.

**Spec:** `docs/superpowers/specs/2026-12-25-S287-entreprise-active-design.md`

## Global Constraints
- L'entreprise est fixée à la création du fil. Ni le LLM ni un appel ultérieur ne la changent.
- Liste blanche : ce qui n'est pas déclaré est refusé. Doute ou erreur de lecture = refus.
- Refus inter-entreprise : « Tu es dans <nom>, change d'entreprise. »
- « Général » : comportement actuel inchangé, sans en-tête ni filtre.
- Agenda vu depuis une entreprise, autres calendriers : `occupe` (défaut), `detail` (lecture seule), `rien`. Réglable sur le web seulement, avec session ; aucun outil de l'assistant ne le modifie.
- Fermés en mode entreprise : mail, documents généraux, mémoire et souvenirs, projets, ciblage, capture, paiement et abonnement Stripe, tout le reste. Ouverts hors Forge : `recherche_web` et les 5 outils d'événements agenda. (La spec citait aussi « le calcul » : la brique `calcul` est un nœud GPU, pas une calculatrice ; elle reste fermée.)
- Branche `s287-entreprise-active`. Commits et déploiement : seulement avec l'accord de l'utilisateur.

## Review Focus
- Identifiant d'une autre entreprise glissé dans un argument secondaire (`sprint_id`, `factureId`) : refus (Task 1).
- Approbation Telegram d'une action d'entreprise, rejouée plus tard sans contexte : elle doit rester dans la même entreprise (Task 4).
- Forge injoignable pendant la vérification d'appartenance : refus, aucune écriture (Task 1).
- Conversation Générale existante à laquelle un appel ajoute `entreprise` : 409, pas de bascule (Task 3).
- Commande vocale depuis une conversation d'entreprise : elle reste dans l'entreprise (Task 6).

---

### Task 1: Verrou dans l'adaptateur Forge

**Files:**
- Create: `briques/forge/portee.py`, `briques/forge/test_portee_s287.py`
- Modify: `briques/forge/main.py` (dépendance globale ; `venture_id` sur `/relances/apercu`, `/relances/executer`, `/relances/journal`, `/crm/import-lot`), `briques/forge/manifest.json`, `briques/forge/gestion.py` (`Spec.entreprise: str | bool = False`, repris par `entree_manifeste`), `briques/forge/Dockerfile` (copier `portee.py`)

**Interfaces:**
- Consumes: `main._appel_protege`, `main._carte_poles(client, venture_id) -> {pole_id: venture_id}`.
- Produces:
  - `portee.PORTEE: dict[tuple[str, str], Regle]`, clé = (méthode, gabarit de route).
  - `portee.verrou(request)` : sans en-tête `X-Entreprise`, ne fait rien ; avec, lève 403 si la route est absente de `PORTEE` ou si la règle échoue.
  - Manifeste : champ `"entreprise"` sur chaque capacité ouverte, valeur `true` (rien à injecter) ou nom du paramètre à forcer (`"venture_id"`, `"ventureId"`, `"id"`).

| Capacités (`forge_` omis) | Règle | `entreprise` |
|---|---|---|
| factures_lister, crm_lister, poles_lister, relances_apercu, relances_journal | requête `venture_id` == en-tête | `venture_id` |
| facture_creer, crm_creer, crm_importer_lot, relances_envoyer | corps (ou requête) `venture_id` == en-tête | `venture_id` |
| venture_lire, venture_poles, venture_emetteur_lire, venture_emetteur_definir | chemin `{id}` == en-tête | `id` |
| tva_suivi, tva_simuler | `ventureId` == en-tête | `ventureId` |
| tva_encaissement_ajouter | `ventureId` == en-tête ET `factureId` (si fourni) est une facture de l'entreprise | `ventureId` |
| facture_lire, _modifier, _statut, _transformer, _envoyer, _supprimer | objet : facture | `true` |
| crm_modifier, crm_supprimer | objet : prospect | `true` |
| contrats_lister, _creer ; okr_lister, _creer ; sprints_lister, _creer ; taches_lister, _creer | chemin `{pole_id}` ∈ pôles de l'entreprise | `true` |
| contrat_modifier, _signer, _supprimer ; okr_modifier, _supprimer, _resultat_ajouter ; okr_resultat_maj ; sprint_modifier, _supprimer ; tache_modifier, _supprimer | objet : contrat / okr / résultat clé / sprint / tâche | `true` |

« Objet » : l'id doit figurer dans la réunion des listes du core sur les pôles de l'entreprise (`GET /api/poles/{p}/contrats|okrs|…`, résultats clés dans `okrs[].keyResults`, factures via `GET /api/facturation` filtré sur `poleId`). Reprendre les chemins exacts des routes de liste existantes de l'adaptateur. `sprint_id` dans un corps ou une requête passe la même vérification « sprint ».

- [ ] **Step 1: Tests qui échouent.** Fixture : core simulé avec deux structures A et B, un objet de chaque type dans chacune (modèle `faux_core` de `test_gestion_s265.py`).
  - `test_manifeste_et_portee_concordent` : l'ensemble des (méthode, chemin) des capacités portant `entreprise` == `set(PORTEE)`.
  - `test_route_non_declaree_refusee` : `GET /kb` avec `X-Entreprise: A` → 403 ; sans en-tête → 200.
  - `test_objet_de_B_refuse_dans_A` : paramétré sur toutes les capacités `entreprise` : avec l'id ou le pôle ou la structure de B → 403 et aucun appel d'écriture au core ; avec celui de A → pas 403.
  - `test_sprint_de_B_refuse` : `POST /poles/{poleA}/taches` avec `sprint_id` de B → 403.
  - `test_core_injoignable_refuse` : la liste d'appartenance lève 503 → 403 ou 503, aucune écriture.
  - `test_venture_id_absent_refuse` : `GET /facturation` avec en-tête, sans `venture_id` → 403.
- [ ] **Step 2:** `cd briques/forge && pytest test_portee_s287.py -q` → FAIL (`portee` absent).
- [ ] **Step 3:** Écrire `portee.py` ; l'enregistrer par `FastAPI(dependencies=[Depends(portee.verrou)])` (le corps lu par `await request.json()` reste lisible par la route). Route = `request.scope["route"].path`.
- [ ] **Step 4:** Ajouter le paramètre `venture_id` aux quatre routes et au manifeste ; les trois routes de relances le transmettent au core en `?ventureId=`. Ajouter les champs `entreprise`, puis `python gestion.py`.
- [ ] **Step 5:** `pytest -q` → tout passe.
- [ ] **Step 6:** Commit `forge : verrou d'entreprise dans l'adaptateur (S287)`.

### Task 2: Relances par entreprise dans le core Forge

**Files:** Modify `briques/forge/forge/core/app/relances.py`, `app/routers/relances.py` ; Test `briques/forge/forge/core/tests/test_relances_entreprise.py`

**Interfaces:** Produces : `relances.apercu(user_id, today=None, venture_id: str | None = None)`, même paramètre pour `executer` ; les trois routes acceptent `?ventureId=<uuid>`. Le filtre porte sur `FacturesDocs.pole_id ∈ pôles de la structure` ; le journal est filtré sur les `facture_id` de ces pôles. Sans `ventureId`, inchangé. `ventureId` illisible → 422 (jamais « tout »).

- [ ] Tests : `test_apercu_limite_a_la_structure`, `test_executer_n_envoie_pas_pour_B` (envoi d'e-mail simulé, un seul destinataire : celui de A), `test_journal_filtre`, `test_venture_invalide_422`, `test_sans_venture_inchange`.
- [ ] `.venv_s227/bin/pytest tests/test_relances_entreprise.py -q` → FAIL, implémenter, puis `.venv_s227/bin/pytest -q` → PASS.
- [ ] Commit `forge : relances limitables à une structure (S287)`.

### Task 3: Entreprise du fil et réglages (Cœur)

**Files:** Create `core/entreprises.py`, `core/test_entreprises.py` ; Modify `core/routers/assistant.py`, `core/journal_conversations.py`, `core/outils_communs.py` (`entetes_forge_sortants`)

**Interfaces:**
- Produces:
  - `entreprises.ACTIVE: ContextVar[dict | None]` = `{"id": str, "nom": str}`.
  - `entreprises.reglage(venture_id) -> dict` = `{"agenda": "occupe", "calendrier_id": None}` ; `entreprises.definir(venture_id, **champs) -> dict` ; stockage `/data/entreprises.json` (`ENTREPRISES_PATH`).
  - `async entreprises.lister(registre) -> list[{"id","nom","agenda"}]` via `GET /gestion/ventures` de l'adaptateur.
  - `GET /assistant/entreprises` et `PATCH /assistant/entreprises/{venture_id}` `{"agenda": …}`, tous deux avec `_SESSION` ; valeur inconnue → 400.
  - `POST /assistant/chat` accepte `entreprise` (id). Méta du fil : `venture_id`, `venture_nom`.
  - `journal_conversations.fils(..., venture_id: str | None = None)` : sans valeur, uniquement les fils sans entreprise ; `messages_utilisateur` exclut les fils d'entreprise.
  - `entetes_forge_sortants()` ajoute `X-Entreprise` quand `ACTIVE` est posé.

Règle du chat : fil neuf + `entreprise` connue → mémorisée ; fil avec entreprise → la sienne s'applique, même si le corps l'omet ; corps différent de la méta, ou `entreprise` sur un fil Général non vide → 409 ; id inconnu ou Forge injoignable à la création → 409/503. `ACTIVE` est posé dans la route ET dans le générateur `flux()`. En entreprise : pas de projet, de ciblage, de capture ni d'image.

- [ ] Tests : `test_entreprise_fixee_au_premier_message`, `test_fil_garde_son_entreprise_si_corps_muet`, `test_changement_409`, `test_general_non_vide_409`, `test_liste_separee_par_entreprise`, `test_historique_croise_exclut_les_entreprises`, `test_entete_X_Entreprise`, `test_patch_conversation_ne_change_pas_venture`, `test_reglage_agenda_defaut_occupe`, `test_reglage_sans_session_401`.
- [ ] `cd core && python -m pytest test_entreprises.py -q` → FAIL, implémenter, → PASS.
- [ ] Commit `cœur : une conversation peut appartenir à une entreprise (S287)`.

### Task 4: Porte fermée sur les outils (Cœur)

**Files:** Modify `core/entreprises.py`, `core/catalogue.py` (conserver `"entreprise": decl.get("entreprise")`), `core/outils.py` (`executer`), `core/assistant.py` ; Test `core/test_entreprises_outils.py`

**Interfaces:**
- Consumes: `entreprises.ACTIVE`, champ manifeste `entreprise`.
- Produces:
  - `entreprises.outils_autorises(registre) -> set[str]` = capacités `entreprise` de la brique forge ∪ `{"recherche_web"}` ∪ `AGENDA` (`agenda_consulter`, `agenda_creer_evenement`, `agenda_deplacer_evenement`, `agenda_definir_rappels`, `agenda_supprimer_evenement`).
  - `entreprises.cadrer(nom, args, registre) -> dict` : force le paramètre déclaré à l'id actif ; valeur différente déjà fournie → `ValueError("Tu es dans <nom>, change d'entreprise.")`.

Dans `outils.executer`, avant la sensibilité : entreprise active et outil hors liste → refus avec le même message. Action sensible : les arguments de l'approbation portent `_entreprise` = `ACTIVE`, le résumé est préfixé `[<nom>] ` ; à la reprise (`approbations.REPRISE` posé) `_entreprise` est retiré des arguments et restaure `ACTIVE` pour l'exécution. Hors reprise, un `_entreprise` fourni par le modèle est supprimé.

Dans `assistant.converser`, en entreprise : liste d'outils filtrée, porte progressive coupée, pas de souvenirs proactifs, pas de proprioception, et un message système : « Tu travailles dans l'entreprise « <nom> ». Tu n'accèdes qu'à ses données. Pour une autre entreprise, réponds : « Tu es dans <nom>, change d'entreprise. » Nomme <nom> dans toute demande de confirmation. »

- [ ] Tests : `test_liste_presentee_ne_contient_que_l_autorise`, `test_mail_refuse_dans_une_entreprise`, `test_general_inchange`, `test_venture_id_injecte`, `test_venture_id_different_refuse`, `test_approbation_rejouee_reste_dans_l_entreprise` (reprise sans contexte : l'appel sortant porte `X-Entreprise: A`), `test_approbation_de_A_ne_sert_pas_en_general`, `test_entreprise_forgee_par_le_modele_ignoree`, `test_pas_de_souvenirs_en_entreprise`.
- [ ] `python -m pytest test_entreprises_outils.py -q` → FAIL, implémenter, puis `python -m pytest -q` → PASS.
- [ ] Commit `cœur : porte fermée sur les outils en mode entreprise (S287)`.

### Task 5: Agenda par entreprise

**Files:** Modify `core/entreprises.py`, `core/outils.py` ; Test `core/test_entreprises_agenda.py`

**Interfaces:**
- Consumes: `agenda.lister_evenements(registre, debut, fin)`, `agenda._entetes()`, `agenda._base(registre)`, `entreprises.reglage/definir`.
- Produces:
  - `async entreprises.calendrier(registre) -> str` : calendrier de l'entreprise active, créé une fois par `POST /service/calendars {"nom": <nom>}`, id mémorisé.
  - `async entreprises.agenda_consulter(registre, debut, fin) -> str` (JSON).
  - Dans `executer`, en entreprise : `agenda_consulter` passe par cette fonction ; `agenda_creer_evenement` reçoit `calendrier_id` ; déplacer / rappels / supprimer : `GET /events/{id}` doit renvoyer le `calendar_id` de l'entreprise, sinon refus.

Événements des autres calendriers : `occupe` → exactement `{"titre": "Occupé", "start_at", "end_at", "all_day"}` ; `detail` → l'événement sans `id`, `participants` conservés, avec `"lecture_seule": true` ; `rien` → absent. Un événement sans `calendar_id` est traité comme « autre ».

- [ ] Tests : `test_occupe_ne_laisse_que_l_horaire` (comparaison exacte des clés), `test_detail_lecture_seule_sans_id`, `test_rien`, `test_creation_dans_le_calendrier_de_l_entreprise`, `test_deplacer_un_evenement_d_un_autre_calendrier_refuse`, `test_evenement_introuvable_refuse`, `test_calendrier_cree_une_seule_fois`, `test_general_voit_tout`, `test_occurrence_porte_calendar_id` (sur la forme de `occurrence_en_dict`).
- [ ] `python -m pytest test_entreprises_agenda.py -q` → FAIL, implémenter, → PASS.
- [ ] Commit `cœur : un agenda par entreprise, vue des autres réglable (S287)`.

### Task 6: Boutons sur le web

**Files:** Modify `core/dashboard.html` ; Test `core/test_dashboard.py`

**Interfaces:** Consumes : `GET/PATCH /assistant/entreprises`, `GET /assistant/conversations?entreprise=<id>`, `entreprise` dans le corps de `/assistant/chat`.

- Barre `#asst-entreprises` au-dessus des conversations : `Général` + une case par structure ; texte « Tu travailles dans : <nom> » dans l'en-tête de conversation. Noms insérés par `textContent` (jamais `innerHTML`).
- Cliquer : filtre la liste et ouvre une nouvelle conversation. Ouvrir une conversation reprend son entreprise.
- Sous la barre, en entreprise : choix « Autres agendas : Occupé / Détail / Rien ».
- En entreprise : masquer projets, 📎, dépôt de fichier, puce de ciblage.
- Tous les appels à `/assistant/chat` (texte, voix, mot-clé) passent l'interlocuteur courant et `entreprise`. La voix Unmute, qui n'utilise pas cette route, est désactivée en entreprise.

- [ ] Tests (sur le gabarit, comme les tests existants) : `test_barre_entreprises_presente`, `test_chat_envoie_entreprise`, `test_noms_sans_innerHTML`.
- [ ] `python -m pytest test_dashboard.py test_dashboard_xss.py test_dashboard_gabarit.py -q` → PASS.
- [ ] Vérification navigateur en local (skill `run`) : deux structures A et B ; dans A, créer un devis ; demander les factures de B → « Tu es dans A, change d'entreprise. » ; la conversation de A n'apparaît ni dans B ni dans Général ; dire une commande vocale dans A et voir qu'elle reste dans A.
- [ ] Commit `cœur : boutons d'entreprise dans l'assistant (S287)`.

### Task 7: Déploiement sur le HP (avec accord explicite)

- [ ] Sauvegarder la base Forge et étiqueter les images `:avant-s287` (core Forge, adaptateur, Cœur).
- [ ] Reconstruire et recréer le core Forge (sans `forge-migrate`), l'adaptateur, puis le Cœur (skill `hpworkplace`).
- [ ] Preuve en réel avec deux structures de test : devis dans A, refus sur B, agenda « Occupé ».
- [ ] Fusion dans `main` seulement après accord.
