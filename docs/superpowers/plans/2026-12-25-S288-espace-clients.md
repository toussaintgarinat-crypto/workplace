# Espace clients (S288) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Un client de YOPⁿ accepte un devis en ligne, le paie par étapes et suit l'avancement sur une page à lui.

**Architecture:** Nouvelle brique `briques/clients` : une application de gestion (port 6330, fermée par `CLIENTS_KEY`) et une application publique (port 6340, seule exposée sur internet), sur la même base SQLite. Devis, factures et encaissements restent dans Forge, joints par son adaptateur (port 5700). Le Cœur ajoute l'onglet « Clients » d'une entreprise et les capacités de l'assistant.

**Tech Stack:** Python 3.12, FastAPI 0.115.6, httpx 0.28.1, SQLite, stripe 12.0.1, HTML rendu côté serveur.

**Spec:** `docs/superpowers/specs/2026-12-25-S288-espace-clients-design.md`

## Global Constraints

- Argent en **centimes entiers** dans la brique ; la somme des HT des étapes égale le HT du devis au centime près, **taux par taux**.
- **TVA** : arrondie une fois par taux et par facture, demi supérieur (comme `tva/argent.py::totaux` de Forge). Jamais de `float`. Sans TVA, la page affiche « TVA non applicable, article 293 B du CGI ».
- Livrables : liste d'objets `{type, url, note}` ; seul `type == "lien"` dans cette version (les fichiers viendront plus tard).
- Le client ne voit que les factures **émises**.
- Une facture naît dans Forge seulement sur action de l'utilisateur.
- Un projet appartient à une structure (`venture_id`) et n'est jamais visible depuis une autre.
- Jeton de lien : `secrets.token_urlsafe(32)`, stocké en SHA-256, valable 30 jours, révocable.
- Aucun `.env` n'est écrit par l'agent : l'utilisateur ajoute les variables lui-même.
- Textes en français. Tests : `/usr/local/bin/pytest`. Vérifier la doc avec Context7 avant le code Stripe.

## Review Focus

- Double clic ou reprise sur « demander le paiement » : une seule facture (tâche 5).
- Webhook Stripe rejoué, ou montant différent : un seul encaissement, sinon rien (tâche 6).
- Forge en panne au milieu d'une émission : l'étape reste rejouable sans doublon (tâche 5).
- Nom, libellé ou lien de livrable hostile (`<script>`, `javascript:`) : affiché inerte ou refusé (tâches 4 et 5).
- Devis à plusieurs taux (20 % et 5,5 %) ou montants qui tombent mal : HT exact par taux, TTC identique à celui de la facture Forge (tâches 2 et 5).
- Devis sans adresse client ou sans e-mail : refus clair **avant** le lien, pas au moment de facturer (tâche 3).

---

### Task 1: Adaptateur Forge — adresse client et PDF de facture

**Files:**
- Modify: `briques/forge/main.py` (`facturation_creer`, `facturation_lire`, nouvelle route PDF)
- Test: `briques/forge/test_facture_clients.py`

**Interfaces:**
- Produces: `POST /facturation` accepte `adresse_client: str` (transmis en `clientAdresse`) ; `GET /facturation/{did}` renvoie `client_adresse` et `tva_taux` (lu dans `tvaRaux`) ; `GET /facturation/{did}/pdf` renvoie `application/pdf`, ou le code et le `detail` du core (409 « PDF impossible, il manque : … »).

- [ ] **Step 1: Écrire les tests** (même montage que `test_gestion_s265.py` pour simuler le core)
  - `test_creer_transmet_l_adresse` : le corps reçu par le core contient `clientAdresse == "1 rue A"`.
  - `test_lire_rend_l_adresse_et_le_taux` : `r.json()["client_adresse"] == "1 rue A"` et `r.json()["tva_taux"] == 20`.
  - `test_pdf_relaye` : `content-type == "application/pdf"` et `content == b"%PDF-x"`.
  - `test_pdf_409_garde_le_detail` : `status_code == 409` et `"adresse du client" in detail`.
  - `test_pdf_reste_ferme_avec_x_entreprise` : avec l'en-tête `X-Entreprise`, `403`.
- [ ] **Step 2:** `cd briques/forge && /usr/local/bin/pytest -q test_facture_clients.py` → échecs.
- [ ] **Step 3:** Implémenter `async def facturation_pdf(did: str) -> Response` et les deux champs.
- [ ] **Step 4:** `/usr/local/bin/pytest -q` → tout passe.
- [ ] **Step 5:** Commit `forge : adresse client et PDF de facture par l'adaptateur (S288)`.

### Task 2: Échéancier et stockage

**Files:**
- Create: `briques/clients/{domaine.py,stockage.py,conftest.py,requirements.txt}`
- Test: `briques/clients/test_domaine.py`, `briques/clients/test_stockage.py`

**Interfaces:**
- Produces (`domaine.py`) :
  - `bases_devis(lignes: list[dict], taux_defaut) -> dict[str, int]` : HT en centimes par taux (clé `"20"`, `"5.5"`, `"0"`).
  - `echeancier(modele: str, bases: dict[str, int], lignes: list[dict] | None = None) -> list[dict]` ; `lignes` = `[{libelle, ht_cents, condition, date_due?}]`. Étape = `{rang:int, libelle:str, ht_cents:int, parts:{taux: ht_cents}, tva_cents:int, montant_cents:int (TTC), condition:"accord"|"validation"|"date", date_due:str|None}`. `modele` ∈ `site`, `lots`, `etale`. `site` sans `lignes` = 40 % à l'accord, 60 % à validation. `lots` et `etale` exigent `lignes`. Chaque étape est répartie entre les taux au prorata du HT ; la dernière prend le reste de chaque taux.
  - `verifier(etapes: list[dict], bases: dict[str, int]) -> None` (`ValueError` : somme HT différente, HT ≤ 0, liste vide, `date` sans date).
  - `empreinte(instantane: dict) -> str` (SHA-256 du JSON à clés triées).
- Produces (`stockage.py`, base `CLIENTS_DB`) :
  - `creer_projet(venture_id: str, titre: str, devis: dict, etapes: list[dict]) -> dict`
  - `lire_projet(projet_id: str, venture_id: str | None) -> dict | None` ; `lister(venture_id: str | None) -> list[dict]`
  - `creer_lien(projet_id: str, jours: int = 30) -> str` (remplace l'ancien) ; `revoquer(projet_id: str) -> None` ; `par_jeton(jeton: str) -> dict | None`
  - `decider(projet_id: str, decision: "accepte"|"refuse", nom: str, ip: str) -> bool` (False si déjà décidé)
  - `maj_etape(projet_id: str, rang: int, depuis: tuple[str, ...], **champs) -> bool` (UPDATE conditionnel atomique)
  - Projet : `{id, venture_id, titre, devis, statut:"propose"|"accepte"|"refuse", preuve, livraison_finale, etapes}`. Étape : champs ci-dessus + `etat` (`a_venir`,`livree`,`validee`,`emission`,`facturee`,`payee`), `livrables` (liste), `facture_id`, `facture_numero`.

- [ ] **Step 1: Écrire les tests**
  ```python
  def test_site_40_60_au_centime():
      assert [e["montant_cents"] for e in echeancier("site", {"0": 100001})] == [40000, 60001]
  def test_somme_fausse_refusee():
      with pytest.raises(ValueError): verifier([{"ht_cents": 5, "condition": "accord"}], {"0": 6})
  def test_deux_taux_ht_exact_par_taux():
      e = echeancier("site", {"20": 100001, "5.5": 3333})
      assert {t: sum(x["parts"][t] for x in e) for t in ("20", "5.5")} == {"20": 100001, "5.5": 3333}
      assert all(x["montant_cents"] == x["ht_cents"] + x["tva_cents"] for x in e)
  def test_tva_arrondie_par_taux_demi_superieur():
      e = echeancier("lots", {"5.5": 100}, [{"libelle": "a", "ht_cents": 100, "condition": "accord"}])
      assert (e[0]["tva_cents"], e[0]["montant_cents"]) == (6, 106)
  def test_lien_hache_et_revocable():
      j = stockage.creer_lien(p["id"]); assert stockage.par_jeton(j)["id"] == p["id"]
      assert j.encode() not in Path(os.environ["CLIENTS_DB"]).read_bytes()
      stockage.revoquer(p["id"]); assert stockage.par_jeton(j) is None
  def test_lien_expire():   assert stockage.par_jeton(stockage.creer_lien(p["id"], jours=-1)) is None
  def test_une_seule_decision():
      assert stockage.decider(p["id"], "accepte", "Léa", "1.1.1.1") is True
      assert stockage.decider(p["id"], "refuse", "Léa", "1.1.1.1") is False
  def test_autre_structure():  assert stockage.lire_projet(p["id"], "vB") is None
  ```
- [ ] **Step 2:** `cd briques/clients && /usr/local/bin/pytest -q` → échecs (modules absents).
- [ ] **Step 3:** Implémenter. La preuve = `{decision, nom, ip, date, instantane:{devis, etapes sans état}, empreinte}`.
- [ ] **Step 4:** Tests → passent.
- [ ] **Step 5:** Commit `clients : échéancier et stockage (S288)`.

### Task 3: Gestion — créer un projet depuis un devis

**Files:**
- Create: `briques/clients/{forge.py,main.py}`
- Test: `briques/clients/test_gestion.py`

**Interfaces:**
- Consumes: tâche 2 ; adaptateur `GET /facturation/{did}` (`type`, `client`, `email`, `client_adresse`, `tva_taux`, `montant_ttc`, `montant_ht`, `lignes` en liste ou JSON texte, `numero`, `venture_id`, `emetteur`).
- Produces (`forge.py`, base `FORGE_ADAPTATEUR_URL`, défaut `http://host.docker.internal:5700` ; panne → `HTTPException(502)`) : `devis(did: str) -> dict`.
- Produces (`main.py`) : dépendances `cle` (`X-API-Key == CLIENTS_KEY`, sinon 401) et `structure(x_entreprise, venture_id) -> str | None` (désaccord → 403) ; `GET /sante` ; `POST /projets {venture_id, devis_id, titre, modele, etapes?}` ; `GET /projets` ; `GET /projets/{projet_id}` ; `POST /projets/{projet_id}/lien` → `{lien, expire_le}` (base `CLIENTS_PUBLIC_URL`) ; `DELETE /projets/{projet_id}/lien`. Chaque projet listé porte `a_faire: str` (« demander le paiement de l'étape 1 », « attend le client », …).

- [ ] **Step 1: Écrire les tests** (`forge.devis` remplacé par `monkeypatch`)
  - sans clé → `401` ; `CLIENTS_KEY` absente de l'environnement → `503` (jamais ouvert).
  - devis d'une autre structure → `404` ; `type == "facture"` → `422` ; devis à 20 % de 1000 € HT → `201`, `montant_cents == [48000, 72000]` ; `bases_devis` en désaccord avec `montant_ht` → `422`.
  - `email` vide → `422` « e-mail » ; `client_adresse` vide → `422` « adresse ».
  - création nominale → `201`, `[e["montant_cents"] for e in etapes] == [40000, 60000]` pour 1000 €.
  - `X-Entreprise: vB` : `GET /projets` → `[]`, `GET /projets/{id de vA}` → `404`, `venture_id=vA` → `403`.
- [ ] **Step 2:** Tests → échecs.
- [ ] **Step 3:** Implémenter. Le devis est figé dans le projet à la création.
- [ ] **Step 4:** Tests → passent.
- [ ] **Step 5:** Commit `clients : projets créés depuis un devis Forge (S288)`.

### Task 4: Page publique — lire et accepter

**Files:**
- Create: `briques/clients/{public.py,pages.py}`
- Test: `briques/clients/test_public.py`

**Interfaces:**
- Consumes: `stockage.par_jeton`, `stockage.decider`.
- Produces: application `public.app` : `GET /c/{jeton}` ; `POST /c/{jeton}/decision` (formulaire `decision`, `nom` 2 à 100 caractères) → 303 vers la page ; `GET /sante`. `pages.page_projet(projet: dict, jeton: str, emetteur: dict) -> str`. IP = `CF-Connecting-IP`, sinon adresse de connexion.

- [ ] **Step 1: Écrire les tests**
  - lien inconnu, expiré, révoqué → `404`, même corps dans les trois cas.
  - la page montre titre, lignes du devis, montants des étapes ; en-têtes `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex`.
  - titre `<script>alert(1)</script>` → `"<script>alert" not in r.text`.
  - accepter → projet `accepte`, `preuve["empreinte"] == empreinte(preuve["instantane"])` ; seconde décision → `409`.
  - `public.app` n'a aucune route `/projets` : `GET /projets` → `404`.
- [ ] **Step 2:** Tests → échecs.
- [ ] **Step 3:** Implémenter en HTML serveur (`html.escape` partout), lisible sur téléphone, sans JavaScript.
- [ ] **Step 4:** Tests → passent.
- [ ] **Step 5:** Commit `clients : page du client et accord en ligne (S288)`.

### Task 5: Étapes — livrable, validation, facture, paiement par virement

**Files:**
- Modify: `briques/clients/{forge.py,main.py,public.py,pages.py}`
- Test: `briques/clients/test_etapes.py`

**Interfaces:**
- Consumes: tâche 1.
- Produces (`forge.py`) : `creer_facture(venture_id, client, email, adresse, libelle, parts: dict[str, int]) -> {id, numero, ttc_cents}` (une ligne par taux, `tva` = le taux, `prix_unitaire` = HT de la part) ; `emettre(fid)` (statut `envoyée`) ; `envoyer(fid) -> str` ; `payer(fid, jour: str)` (statut `payée`) ; `pdf(fid) -> bytes`.
- Produces (gestion) : `POST /projets/{projet_id}/etapes/{rang}/livrable {url, note}` (ajoute à `livrables` avec `type: "lien"`) ; `POST …/{rang}/paiement` ; `POST …/{rang}/paye` ; `POST /projets/{projet_id}/livraison {url}`.
- Produces (public) : `POST /c/{jeton}/etapes/{rang}/valider` ; `GET /c/{jeton}/factures/{rang}.pdf`.

Règles : paiement possible si projet `accepte` et (`condition == "accord"` ou `"date"` avec état `a_venir`, ou `"validation"` avec état `validee`). Ordre : réserver l'étape (`emission`) → créer la facture et **enregistrer aussitôt `facture_id`** → `emettre` → `facturee` → `envoyer`. Échec avant `facturee` : retour à l'état d'avant, `facture_id` conservé et réutilisé. Échec d'`envoyer` seul : la facture reste émise, la réponse le dit. Libellé : `"{libelle} — devis {numero}"` ; la dernière étape ajoute `", après les factures {numeros}"`.

- [ ] **Step 1: Écrire les tests** (`forge.*` factices qui comptent les appels)
  - paiement avant accord → `409` ; étape `validation` non validée → `409`.
  - deux demandes de suite → une seule `creer_facture`, la seconde `409`.
  - `emettre` lève une fois → état revenu, deuxième essai → `creer_facture` appelée **une fois au total**.
  - `envoyer` lève → `200`, `envoye is False`, état `facturee`.
  - étape à deux taux → la facture a deux lignes ; `ttc_cents == montant_cents` de l'étape.
  - Forge refuse l'émission (`409`, franchise avec TVA) → son `detail` est affiché tel quel, l'étape reste rejouable.
  - PDF d'une étape non facturée → `404` ; facturée → `200`.
  - livrable `javascript:alert(1)` → `422`.
  - `livraison_finale` absente de la page tant qu'une étape n'est pas `payee`, présente ensuite.
  - `paye` deux fois → `payer` appelée une fois.
- [ ] **Step 2:** Tests → échecs.
- [ ] **Step 3:** Implémenter. La page affiche IBAN et numéro de facture pour chaque étape `facturee`.
- [ ] **Step 4:** Tests → passent.
- [ ] **Step 5:** Commit `clients : étapes, factures et virement (S288)`.

### Task 6: Paiement par carte (Stripe)

**Files:**
- Create: `briques/clients/carte.py`
- Modify: `briques/clients/{public.py,pages.py,requirements.txt}`
- Test: `briques/clients/test_carte.py`

**Interfaces:**
- Produces: `carte.configuree() -> bool` (`STRIPE_SECRET_KEY` et `STRIPE_WEBHOOK_SECRET`) ; `carte.session(projet: dict, etape: dict, retour: str) -> str` (URL Checkout, une ligne `eur` de `montant_cents`, metadata `projet_id`, `rang`) ; `POST /c/{jeton}/etapes/{rang}/carte` → 303 ; `POST /stripe/webhook`.

- [ ] **Step 1: Écrire les tests**
  - sans clés : pas de bouton « Payer par carte », route → `404`.
  - signature fausse → `400`, rien ne change.
  - `checkout.session.completed` signé (HMAC calculé dans le test), `paid`, bon montant → `payee`, `payer` appelée une fois ; rejoué → `200`, toujours une fois.
  - `amount_total` différent ou `payment_status == "unpaid"` → étape inchangée.
  - `payer` lève → `500` et étape `facturee` (Stripe réessaiera).
- [ ] **Step 2:** Tests → échecs.
- [ ] **Step 3:** Implémenter avec `stripe.checkout.Session.create` et `stripe.Webhook.construct_event`.
- [ ] **Step 4:** `/usr/local/bin/pytest -q` → passent.
- [ ] **Step 5:** Commit `clients : paiement par carte, dormant sans clés (S288)`.

### Task 7: Cœur — onglet « Clients » et assistant

**Files:**
- Create: `briques/clients/{manifest.json,page_gestion.py}`, `core/routers/clients_proxy.py`, `core/test_entreprises_clients.py`
- Modify: `briques/clients/main.py`, `core/{main.py,dashboard.html,outils_communs.py,entreprises.py}`

**Interfaces:**
- Produces: `GET /` de la brique (page de gestion : liste, création, lien, livrable, paiement, « reçu » ; appels préfixés par `window.CLIENTS_API_BASE`) ; proxy `/clients-app/e/{venture_id}/…` qui pose `X-Entreprise` et la clé (motif `mail_proxy.py`, session obligatoire) ; `_entetes_brique("clients")` pose `X-Entreprise` quand une entreprise est active ; `outils_autorises` accepte les capacités `entreprise` des briques `forge` **et** `clients`.
- Capacités du manifeste (`"entreprise": "venture_id"`, port 6330) : `clients_projets_lister` (lecture), `clients_projet_creer` (action), `clients_lien_generer` et `clients_demander_paiement` (action, `"sensibilite": "donnees"`).

- [ ] **Step 1: Écrire les tests** (modèle `core/test_entreprises_mail.py`)
  - dans `vA`, les quatre capacités sont autorisées ; `cadrer` impose `venture_id == "vA"` et refuse `vB`.
  - `_entetes_brique("clients")["X-Entreprise"] == "vA"`.
  - les deux capacités sensibles portent `sensibilite == "donnees"`.
  - le proxy envoie `X-Entreprise: vA` même si le navigateur en envoie un autre ; sans session → refus.
- [ ] **Step 2:** `cd core && /usr/local/bin/pytest -q test_entreprises_clients.py` → échecs.
- [ ] **Step 3:** Implémenter. En « Général », l'onglet dit « Choisis une entreprise ».
- [ ] **Step 4:** Tests Cœur et brique → passent (13 échecs smoke et 1 « Ajoute du lait » préexistants).
- [ ] **Step 5:** Essai navigateur local du parcours complet (Forge factice), captures à l'utilisateur.
- [ ] **Step 6:** Commit `cœur : onglet Clients d'une entreprise (S288)`.

### Task 8: Mise en ligne (sur accord de l'utilisateur)

**Files:**
- Create: `briques/clients/{Dockerfile,docker-compose.yml,README.md}`
- Modify: `.env.example`, `HANDOFF.md` s'il existe

**Interfaces:**
- Produces: services `clients` (`uvicorn main:app`, 6330) et `clients-public` (`uvicorn public:app --no-access-log`, 6340, pour ne pas journaliser les jetons), même image et même volume.

- [ ] **Step 1:** `docker compose config` puis construction locale → images construites.
- [ ] **Step 2:** L'utilisateur ajoute au `.env` du HP : `CLIENTS_KEY`, `CLIENTS_PUBLIC_URL=https://clients.yourownpro.com` (Stripe plus tard).
- [ ] **Step 3:** Étiqueter les images en service (`:avant-s288`), tirer `main`, construire `forge-adapter`, `clients`, le Cœur.
- [ ] **Step 4:** Vérifier : `6330/projets` sans clé → `401` ; `6340/sante` → `200` ; `6340/projets` → `404`.
- [ ] **Step 5:** Cloudflare : route `clients.yourownpro.com` → `HP:6340`, **sans** Access. Vérifier depuis l'extérieur qu'aucun autre hôte n'a changé.
- [ ] **Step 6:** Essai réel avec un devis de test à l'adresse de l'utilisateur. Attention : la facture émise est définitive et prend un numéro ; demander avant.
