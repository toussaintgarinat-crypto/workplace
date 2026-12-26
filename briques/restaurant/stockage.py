"""Stockage SQLite (stdlib) de la brique « restaurant », cloisonné par compte.

Hiérarchie des données :
    Compte (restaurateur)
      └─ Restaurant(s)            ← un restaurateur peut en gérer plusieurs
           ├─ Table(s)           ← chacune porte un code opaque → QR public
           ├─ Plat(s)            ← la carte (prix, dispo, plat du jour)
           ├─ Commande(s)        ← par convive (prénom/siège), envoyée en cuisine
           │     └─ Ligne(s)     ← plats commandés (snapshot du prix au moment T)
           └─ Paiement(s)        ← parts réglées (mock en ligne / espèces au comptoir)

ISOLATION (fail-closed) : toute lecture/écriture côté restaurateur exige le compte
propriétaire. Une fonction `_possede(compte_id, restaurant_id)` garde l'accès : un
restaurateur ne peut JAMAIS toucher au restaurant d'un autre. Les routes CLIENT (QR)
n'ont pas de compte : elles passent par le CODE de table (capability), qui ne donne
accès qu'à ce restaurant / cette table.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import domaine
import caisse as cs
import fidelite_domaine as fd
import avis_domaine as ad
import attente_domaine as ad_att
import reservation_domaine as rd
import vente_distance as vd

DB_PATH = os.getenv("RESTAURANT_DB", "/data/restaurant.db")


def _maintenant() -> str:
    return datetime.now(timezone.utc).isoformat()


def _id() -> str:
    return uuid.uuid4().hex


def _code_table() -> str:
    """Code opaque d'une table (sert de capability dans l'URL du QR). Court mais non devinable."""
    return secrets.token_urlsafe(9)


def _nouveau_pin() -> str:
    """PIN à 4 chiffres (zéros de tête conservés) d'une session de table — court à dicter."""
    return f"{secrets.randbelow(10 ** domaine.LONGUEUR_PIN):0{domaine.LONGUEUR_PIN}d}"


_PRETS: set = set()
_VERROU_SCHEMA = threading.RLock()


def _une_fois(c: sqlite3.Connection, quoi: str, preparer) -> None:
    """Schéma et migrations UNE fois par fichier de base et par processus. Les rejouer à chaque
    accès prenait un verrou d'écriture : 20 lectures simultanées duraient 25 s (S292)."""
    cle = (DB_PATH, os.stat(DB_PATH).st_ino, quoi)
    if cle not in _PRETS:
        with _VERROU_SCHEMA:
            if cle not in _PRETS:
                preparer(c)
                c.commit()
                _PRETS.add(cle)


def _conn() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    _une_fois(c, "brique", _preparer_schema)
    return c


def _preparer_schema(c: sqlite3.Connection) -> None:
    c.executescript(
        """
        -- Équipe d'un restaurant (S268) : connexion par nom + code, rôle limité.
        CREATE TABLE IF NOT EXISTS membres (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, nom TEXT NOT NULL,
            role TEXT NOT NULL, code_hache TEXT NOT NULL,
            jeton_version INTEGER NOT NULL DEFAULT 1, actif INTEGER NOT NULL DEFAULT 1,
            cree_le TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_membre_nom ON membres(restaurant_id, nom COLLATE NOCASE);

        CREATE TABLE IF NOT EXISTS comptes (
            id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
            mot_de_passe TEXT NOT NULL, nom TEXT, jeton_version INTEGER NOT NULL DEFAULT 1,
            cree_le TEXT);

        CREATE TABLE IF NOT EXISTS restaurants (
            id TEXT PRIMARY KEY, compte_id TEXT NOT NULL, nom TEXT,
            devise TEXT DEFAULT 'EUR', tva_taux REAL NOT NULL DEFAULT 10.0,
            pin_requis INTEGER NOT NULL DEFAULT 0, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_resto_compte ON restaurants(compte_id);

        CREATE TABLE IF NOT EXISTS tables (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, numero TEXT,
            code TEXT NOT NULL UNIQUE, session_courante INTEGER NOT NULL DEFAULT 1,
            code_pin TEXT, nom_session TEXT, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_table_resto ON tables(restaurant_id);

        CREATE TABLE IF NOT EXISTS plats (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, nom TEXT,
            description TEXT, prix_cents INTEGER NOT NULL DEFAULT 0, photo TEXT,
            categorie TEXT DEFAULT '',
            formats TEXT DEFAULT '[]',
            stock INTEGER,
            station TEXT DEFAULT 'cuisine', service TEXT DEFAULT 'plat',
            disponible INTEGER NOT NULL DEFAULT 1, plat_du_jour INTEGER NOT NULL DEFAULT 0,
            ordre INTEGER NOT NULL DEFAULT 0, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_plat_resto ON plats(restaurant_id);

        CREATE TABLE IF NOT EXISTS commandes (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, table_id TEXT NOT NULL,
            session_id INTEGER NOT NULL DEFAULT 1,
            convive TEXT, statut TEXT NOT NULL DEFAULT 'en_cuisine', cree_le TEXT,
            station TEXT NOT NULL DEFAULT 'cuisine');
        CREATE INDEX IF NOT EXISTS idx_cmd_resto ON commandes(restaurant_id);
        CREATE INDEX IF NOT EXISTS idx_cmd_table ON commandes(table_id);

        CREATE TABLE IF NOT EXISTS lignes (
            id TEXT PRIMARY KEY, commande_id TEXT NOT NULL, plat_id TEXT,
            nom_plat TEXT, prix_cents INTEGER NOT NULL DEFAULT 0, quantite INTEGER NOT NULL DEFAULT 1);
        CREATE INDEX IF NOT EXISTS idx_ligne_cmd ON lignes(commande_id);

        CREATE TABLE IF NOT EXISTS paiements (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, table_id TEXT NOT NULL,
            session_id INTEGER NOT NULL DEFAULT 1,
            convive TEXT, montant_cents INTEGER NOT NULL, pourboire_cents INTEGER NOT NULL DEFAULT 0,
            moyen TEXT NOT NULL, regle_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_paie_table ON paiements(table_id);

        -- Tickets archivés à la clôture d'une table (justificatif + historique).
        CREATE TABLE IF NOT EXISTS tickets (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, table_id TEXT NOT NULL,
            session_id INTEGER NOT NULL, numero TEXT, donnees TEXT NOT NULL, cloture_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_ticket_resto ON tickets(restaurant_id);

        -- Avis clients (note 1–5 + commentaire), laissés via le QR de table. Un avis par
        -- (table, session, convive) : un convive corrige le sien sur une même visite (upsert).
        -- Ventes à emporter / en livraison (S270). Une vente = 1..n `commandes` (cuisine/bar,
        -- reliées par commandes.vente_id). `code_suivi` = capability du client (suivi sans compte).
        CREATE TABLE IF NOT EXISTS ventes (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, numero INTEGER NOT NULL,
            code_suivi TEXT NOT NULL UNIQUE, mode TEXT NOT NULL,
            statut TEXT NOT NULL DEFAULT 'attente_paiement',
            client_nom TEXT NOT NULL, client_tel TEXT NOT NULL,
            adresse TEXT, lat REAL, lon REAL, distance_km REAL,
            pret_pour TEXT, notes TEXT DEFAULT '',
            sous_total_cents INTEGER NOT NULL, frais_cents INTEGER NOT NULL DEFAULT 0,
            total_cents INTEGER NOT NULL, moyen TEXT, paye_le TEXT, cree_le TEXT, maj_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_vente_resto ON ventes(restaurant_id, cree_le);

        -- Réservations (S279a). `code` = capability du client (annulation/consultation sans compte).
        CREATE TABLE IF NOT EXISTS reservations (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, code TEXT NOT NULL UNIQUE,
            nom TEXT NOT NULL, telephone TEXT NOT NULL, email TEXT DEFAULT '',
            date TEXT NOT NULL, heure TEXT NOT NULL, couverts INTEGER NOT NULL,
            note TEXT DEFAULT '', statut TEXT NOT NULL DEFAULT 'confirmee',
            annulee_le TEXT, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_resa_jour ON reservations(restaurant_id, date);

        -- Intégration caisse (S281). Clé API par restaurant (seule l'empreinte est stockée), additions
        -- poussées (ref de la caisse UNIQUE par restaurant = idempotence), webhooks sortants (boîte
        -- d'envoi avec reprises) et journal des appels.
        CREATE TABLE IF NOT EXISTS caisse_cles (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, nom TEXT NOT NULL, empreinte TEXT NOT NULL,
            cree_le TEXT, revoquee_le TEXT, derniere_utilisation TEXT);
        CREATE TABLE IF NOT EXISTS caisse_additions (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, ref TEXT NOT NULL, table_id TEXT NOT NULL,
            session_id INTEGER NOT NULL, commande_id TEXT, convive TEXT, empreinte TEXT,
            total_cents INTEGER NOT NULL, statut TEXT NOT NULL DEFAULT 'ouverte',
            cree_le TEXT, maj_le TEXT, paye_le TEXT, UNIQUE (restaurant_id, ref));
        CREATE TABLE IF NOT EXISTS caisse_config (
            restaurant_id TEXT PRIMARY KEY, webhook_url TEXT, webhook_secret TEXT);
        CREATE TABLE IF NOT EXISTS caisse_evenements (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, type TEXT NOT NULL, corps TEXT NOT NULL,
            statut TEXT NOT NULL DEFAULT 'attente', tentatives INTEGER NOT NULL DEFAULT 0,
            prochain_essai TEXT, livre_le TEXT, derniere_erreur TEXT, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_caisse_ev ON caisse_evenements(statut, prochain_essai);
        CREATE TABLE IF NOT EXISTS caisse_journal (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, cle_id TEXT, methode TEXT, chemin TEXT,
            http INTEGER, ref TEXT, detail TEXT, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_caisse_jr ON caisse_journal(restaurant_id, cree_le);

        -- Fidélité (S280). Identifiant e-mail OU téléphone, vérifié par code ; consentement RGPD horodaté.
        CREATE TABLE IF NOT EXISTS clients_fidelite (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, canal TEXT NOT NULL,
            identifiant TEXT NOT NULL, nom TEXT DEFAULT '', points INTEGER NOT NULL DEFAULT 0,
            visites INTEGER NOT NULL DEFAULT 0, consentement_le TEXT, verifie_le TEXT, cree_le TEXT,
            code_hash TEXT, code_expire_le TEXT, code_essais INTEGER NOT NULL DEFAULT 0,
            UNIQUE (restaurant_id, canal, identifiant));
        -- `ref` UNIQUE = idempotence : un paiement ne crédite JAMAIS deux fois. Sans donnée
        -- personnelle : conservé (client_id vidé) après effacement RGPD pour ne pas re-créditer.
        CREATE TABLE IF NOT EXISTS fidelite_mouvements (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, client_id TEXT,
            ref TEXT NOT NULL UNIQUE, type TEXT NOT NULL, points INTEGER NOT NULL, cree_le TEXT);

        -- Convives reconnus par leur badge (S291), le temps d'une session de table.
        CREATE TABLE IF NOT EXISTS badges_table (
            table_id TEXT NOT NULL, session_id INTEGER NOT NULL, profil_id TEXT NOT NULL,
            convive TEXT NOT NULL, PRIMARY KEY (table_id, session_id, profil_id));

        -- Paiements de TABLE en cours de règlement par carte (S275) : le convive a ouvert un
        -- paiement dans le rail mais l'argent n'a pas encore bougé. La ligne `paiements` (ce qui
        -- solde l'addition) n'est écrite qu'à la CONFIRMATION du rail, jamais avant.
        CREATE TABLE IF NOT EXISTS paiements_attente (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, table_id TEXT NOT NULL,
            convive TEXT, mode TEXT NOT NULL, parts INTEGER NOT NULL DEFAULT 0,
            montant_demande_cents INTEGER NOT NULL DEFAULT 0,
            pourboire_cents INTEGER NOT NULL DEFAULT 0, charge_cents INTEGER NOT NULL,
            rail_paiement_id TEXT NOT NULL, statut TEXT NOT NULL DEFAULT 'attente', cree_le TEXT);

        -- Approvisionnement (S271) : fournisseurs, produits en stock, recettes, mouvements, bons.
        CREATE TABLE IF NOT EXISTS fournisseurs (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, nom TEXT NOT NULL,
            contact TEXT DEFAULT '', email TEXT DEFAULT '', telephone TEXT DEFAULT '',
            delai_jours INTEGER NOT NULL DEFAULT 2, jours_couverture INTEGER NOT NULL DEFAULT 7,
            note TEXT DEFAULT '', cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_four_resto ON fournisseurs(restaurant_id);

        CREATE TABLE IF NOT EXISTS produits (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, nom TEXT NOT NULL,
            unite TEXT NOT NULL DEFAULT 'kg', stock REAL NOT NULL DEFAULT 0,
            seuil REAL NOT NULL DEFAULT 0, lot REAL NOT NULL DEFAULT 0,
            fournisseur_id TEXT, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_prod_resto ON produits(restaurant_id);


        -- S284 — hygiène (HACCP) : relevés de température, plan de nettoyage, lots/DLC.
        CREATE TABLE IF NOT EXISTS hy_appareils (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, nom TEXT NOT NULL, type TEXT NOT NULL,
            temp_min REAL NOT NULL, temp_max REAL NOT NULL, frequence_h INTEGER NOT NULL DEFAULT 12,
            actif INTEGER NOT NULL DEFAULT 1, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_hy_app ON hy_appareils(restaurant_id);
        CREATE TABLE IF NOT EXISTS hy_releves (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, appareil_id TEXT NOT NULL,
            appareil_nom TEXT, valeur REAL NOT NULL, conforme INTEGER NOT NULL, par TEXT DEFAULT '',
            action_corrective TEXT DEFAULT '', alerte TEXT DEFAULT '', cree_le TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_hy_rel ON hy_releves(appareil_id, cree_le);
        CREATE TABLE IF NOT EXISTS hy_taches (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, nom TEXT NOT NULL, zone TEXT DEFAULT '',
            frequence TEXT NOT NULL, actif INTEGER NOT NULL DEFAULT 1, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_hy_tac ON hy_taches(restaurant_id);
        CREATE TABLE IF NOT EXISTS hy_nettoyages (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, tache_id TEXT NOT NULL, tache_nom TEXT,
            par TEXT DEFAULT '', note TEXT DEFAULT '', cree_le TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_hy_net ON hy_nettoyages(tache_id, cree_le);
        CREATE TABLE IF NOT EXISTS hy_lots (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, produit TEXT NOT NULL,
            fournisseur TEXT DEFAULT '', numero_lot TEXT DEFAULT '', origine TEXT DEFAULT '',
            quantite TEXT DEFAULT '', dlc TEXT, jours_apres_ouverture INTEGER, dlc_ouverture TEXT,
            ouvert_le TEXT, statut TEXT NOT NULL DEFAULT 'en_stock', lu_par_ia INTEGER NOT NULL DEFAULT 0,
            par TEXT DEFAULT '', recu_le TEXT NOT NULL, cloture_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_hy_lot ON hy_lots(restaurant_id, statut);
        -- Une alerte par (objet, jour) : jamais de pluie de mails, résultat par canal conservé.
        CREATE TABLE IF NOT EXISTS hy_alertes (
            cle TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, texte TEXT, resultat TEXT, cree_le TEXT);

        CREATE TABLE IF NOT EXISTS recettes (
            plat_id TEXT NOT NULL, produit_id TEXT NOT NULL, quantite REAL NOT NULL,
            PRIMARY KEY (plat_id, produit_id));

        -- ref = id de la ligne de commande qui a consommé (permet de restituer précisément).
        CREATE TABLE IF NOT EXISTS mouvements (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, produit_id TEXT NOT NULL,
            delta REAL NOT NULL, motif TEXT NOT NULL, ref TEXT, cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_mvt_prod ON mouvements(produit_id, cree_le);
        CREATE INDEX IF NOT EXISTS idx_mvt_ref ON mouvements(ref);

        CREATE TABLE IF NOT EXISTS bons (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, fournisseur_id TEXT NOT NULL,
            numero INTEGER NOT NULL, statut TEXT NOT NULL DEFAULT 'validee',
            lignes TEXT NOT NULL, note TEXT DEFAULT '', cree_le TEXT, maj_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_bon_resto ON bons(restaurant_id);

        CREATE TABLE IF NOT EXISTS avis (
            id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL, table_id TEXT NOT NULL,
            session_id INTEGER NOT NULL, convive TEXT, note INTEGER NOT NULL,
            commentaire TEXT DEFAULT '', cree_le TEXT);
        CREATE INDEX IF NOT EXISTS idx_avis_resto ON avis(restaurant_id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_avis_visite ON avis(table_id, session_id, convive);
        """
    )
    # Migrations douces (bases d'avant v0.2.0) : ajoute les colonnes manquantes.
    def _colonnes(table):
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
    if "jeton_version" not in _colonnes("comptes"):
        c.execute("ALTER TABLE comptes ADD COLUMN jeton_version INTEGER NOT NULL DEFAULT 1")
    if "role" not in _colonnes("comptes"):
        # Rôle du compte (S167) : 'admin' = accès total via la surface /service (peut viser
        # n'importe quel restaurant) ; 'tenant' (défaut) = cloisonné à ses propres restos.
        # Le Cœur transmet l'identité de l'appelant en X-Compte-Id ; service_garde lit ce rôle.
        c.execute("ALTER TABLE comptes ADD COLUMN role TEXT NOT NULL DEFAULT 'tenant'")
    if "rail_paiement_id" not in _colonnes("ventes"):
        # S275 : paiement du rail ouvert pour cette vente (carte à confirmer par le client).
        c.execute("ALTER TABLE ventes ADD COLUMN rail_paiement_id TEXT")
    if "tva_taux" not in _colonnes("restaurants"):
        c.execute("ALTER TABLE restaurants ADD COLUMN tva_taux REAL NOT NULL DEFAULT 10.0")
    if "pin_requis" not in _colonnes("restaurants"):
        # Réglage opt-in : exiger un code partagé pour rejoindre une table (S82). Défaut 0
        # = table ouverte (comportement historique : tout scan du QR rejoint directement).
        c.execute("ALTER TABLE restaurants ADD COLUMN pin_requis INTEGER NOT NULL DEFAULT 0")
    if "rail_compte_id" not in _colonnes("restaurants"):
        # Compte connecté du restaurant dans la brique paiements (rail 6020, S166). None =
        # rail non activé → le paiement en ligne reste le MOCK local honnête (comportement
        # historique). Renseigné via /restaurants/{id}/rail/activer.
        c.execute("ALTER TABLE restaurants ADD COLUMN rail_compte_id TEXT")
    tcol = _colonnes("tables")
    if "session_courante" not in tcol:
        c.execute("ALTER TABLE tables ADD COLUMN session_courante INTEGER NOT NULL DEFAULT 1")
    if "code_pin" not in tcol:
        # PIN de la SESSION COURANTE (None = pas encore démarrée / table ouverte). Effacé à
        # la clôture pour que le groupe suivant reparte vierge.
        c.execute("ALTER TABLE tables ADD COLUMN code_pin TEXT")
    if "nom_session" not in tcol:
        # Nom RIGOLO de la tablée en cours (« Les Gloutons »), choisi par les convives (S85).
        # Souvenir affiché côté client ; None = table sans surnom. Effacé à la clôture comme
        # le PIN → le groupe suivant repart vierge.
        c.execute("ALTER TABLE tables ADD COLUMN nom_session TEXT")
    tcol = _colonnes("tables")
    if "x" not in tcol:
        # S269 plan de salle : position (% du plan, NULL = non placée), forme, places, appel.
        for col, typ in (("x", "REAL"), ("y", "REAL"), ("forme", "TEXT DEFAULT 'carree'"),
                         ("places", "INTEGER DEFAULT 4"), ("appel", "TEXT"), ("appel_le", "TEXT")):
            c.execute(f"ALTER TABLE tables ADD COLUMN {col} {typ}")
    if "numero_interne" not in _colonnes("tables"):
        # S276 : numéro INTERNE du restaurant, fixe (jamais modifié ni réutilisé), distinct du
        # NOM affiché (`numero`, choisi par le restaurateur). Le compteur vit sur le restaurant
        # pour ne jamais redonner un numéro après suppression.
        c.execute("ALTER TABLE tables ADD COLUMN numero_interne INTEGER")
    if "prochain_numero_table" not in _colonnes("restaurants"):
        c.execute("ALTER TABLE restaurants ADD COLUMN prochain_numero_table INTEGER")
    _numeroter_tables(c)
    pcol = _colonnes("plats")
    if "categorie" not in pcol:
        c.execute("ALTER TABLE plats ADD COLUMN categorie TEXT DEFAULT ''")
    if "formats" not in pcol:
        # Formats/tailles d'un plat (ex. bière 25cl/50cl/1L/girafe) : JSON
        # [{"taille": "...", "prix_cents": n}]. Vide = plat à prix unique (prix_cents).
        c.execute("ALTER TABLE plats ADD COLUMN formats TEXT DEFAULT '[]'")
    if "stock" not in pcol:
        # Stock optionnel : NULL = illimité (défaut) ; entier = unités restantes,
        # décompté ATOMIQUEMENT à la commande (anti-survente) → rupture auto à 0.
        c.execute("ALTER TABLE plats ADD COLUMN stock INTEGER")
    if "station" not in pcol:
        # S267 : station (cuisine|bar) et service (entree|plat|dessert) d'un plat. Les plats
        # existants sont rattrapés depuis leur catégorie (Boissons → bar, Desserts → dessert…).
        c.execute("ALTER TABLE plats ADD COLUMN station TEXT DEFAULT 'cuisine'")
        c.execute("ALTER TABLE plats ADD COLUMN service TEXT DEFAULT 'plat'")
        for pr in c.execute("SELECT id, categorie FROM plats").fetchall():
            c.execute("UPDATE plats SET station=?, service=? WHERE id=?",
                      (domaine.deduire_station(pr["categorie"]),
                       domaine.deduire_service(pr["categorie"]), pr["id"]))
    if "vente_cfg" not in _colonnes("restaurants"):
        # S270 : réglages emporter/livraison (JSON validé par vente_distance.normaliser_config).
        c.execute("ALTER TABLE restaurants ADD COLUMN vente_cfg TEXT NOT NULL DEFAULT '{}'")
    for col, typ in (("empreinte_id", "TEXT"), ("consentement_cents", "INTEGER NOT NULL DEFAULT 0"),
                     ("consentement_le", "TEXT"), ("penalite_statut", "TEXT"),
                     ("penalite_cents", "INTEGER NOT NULL DEFAULT 0"), ("penalite_le", "TEXT"),
                     ("rappel_le", "TEXT"), ("rappel_sms", "TEXT"), ("rappel_mail", "TEXT")):
        if col not in _colonnes("reservations"):
            c.execute(f"ALTER TABLE reservations ADD COLUMN {col} {typ}")   # S279b
    if "fidelite_cfg" not in _colonnes("restaurants"):
        c.execute("ALTER TABLE restaurants ADD COLUMN fidelite_cfg TEXT NOT NULL DEFAULT '{}'")   # S280
    if "attente_cfg" not in _colonnes("restaurants"):
        c.execute("ALTER TABLE restaurants ADD COLUMN attente_cfg TEXT NOT NULL DEFAULT '{}'")   # S282d
    if "prep_min" not in _colonnes("plats"):
        c.execute("ALTER TABLE plats ADD COLUMN prep_min INTEGER")   # S282b : minutes/portion, NULL = défaut
    if "avis_cfg" not in _colonnes("restaurants"):
        c.execute("ALTER TABLE restaurants ADD COLUMN avis_cfg TEXT NOT NULL DEFAULT '{}'")   # S282
    if "resa_cfg" not in _colonnes("restaurants"):
        # S279a : réglages de réservation (JSON validé par reservation_domaine.normaliser_config).
        c.execute("ALTER TABLE restaurants ADD COLUMN resa_cfg TEXT NOT NULL DEFAULT '{}'")
    if "vente_id" not in _colonnes("commandes"):
        # S270 : commande rattachée à une vente à emporter/livrée (table_id vide dans ce cas).
        c.execute("ALTER TABLE commandes ADD COLUMN vente_id TEXT")
    if "station" not in _colonnes("commandes"):
        c.execute("ALTER TABLE commandes ADD COLUMN station TEXT NOT NULL DEFAULT 'cuisine'")
    if "session_id" not in _colonnes("commandes"):
        c.execute("ALTER TABLE commandes ADD COLUMN session_id INTEGER NOT NULL DEFAULT 1")
    if "notes" not in _colonnes("lignes"):
        # Note libre par ligne (« sans oignon », « bien cuit ») saisie à la fiche plat (S81).
        c.execute("ALTER TABLE lignes ADD COLUMN notes TEXT DEFAULT ''")
    pc = _colonnes("paiements")
    if "session_id" not in pc:
        c.execute("ALTER TABLE paiements ADD COLUMN session_id INTEGER NOT NULL DEFAULT 1")
    if "pourboire_cents" not in pc:
        c.execute("ALTER TABLE paiements ADD COLUMN pourboire_cents INTEGER NOT NULL DEFAULT 0")


# ── Comptes (restaurateurs) ──────────────────────────────────────
def creer_compte(email: str, mot_de_passe_hache: str, nom: str = "") -> dict:
    """Crée un compte restaurateur. Lève sqlite3.IntegrityError si l'email existe déjà."""
    cid = _id()
    with _conn() as c:
        c.execute("INSERT INTO comptes (id, email, mot_de_passe, nom, cree_le) VALUES (?,?,?,?,?)",
                  (cid, email.strip().lower(), mot_de_passe_hache, nom.strip(), _maintenant()))
    return {"id": cid, "email": email.strip().lower(), "nom": nom.strip()}


def compte_par_email(email: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM comptes WHERE email=?", (email.strip().lower(),)).fetchone()
    return dict(r) if r else None


def compte_par_id(compte_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT id, email, nom, jeton_version, role, cree_le FROM comptes WHERE id=?",
                      (compte_id,)).fetchone()
    return dict(r) if r else None


def role_du_compte(compte_id: str) -> str | None:
    """Rôle d'un compte ('admin' ou 'tenant'), ou None si le compte n'existe pas (S167)."""
    with _conn() as c:
        r = c.execute("SELECT role FROM comptes WHERE id=?", (compte_id,)).fetchone()
    return r["role"] if r else None


def ensure_admin(compte_id: str) -> None:
    """Garantit au boot un compte 'admin' d'id DÉTERMINISTE (S167).

    Idempotent : ne crée le compte que s'il manque (le Cœur et la brique s'accordent sur
    le même id via ADMIN_COMPTE_ID, sans jamais se copier d'identifiant). C'est un
    PRINCIPAL DE SERVICE (god-mode par bypass, il n'a pas besoin de posséder des restos) :
    email synthétique dédié (jamais l'email réel de l'utilisateur → pas de collision avec
    un compte restaurateur), mot de passe non utilisable (l'admin pilote par la clé de
    service, pas par login). Si l'id existe déjà (ex. promu à la main), on force role='admin'."""
    with _conn() as c:
        existe = c.execute("SELECT id FROM comptes WHERE id=?", (compte_id,)).fetchone()
        if existe:
            c.execute("UPDATE comptes SET role='admin' WHERE id=?", (compte_id,))
        else:
            c.execute(
                "INSERT INTO comptes (id, email, mot_de_passe, nom, role, cree_le) "
                "VALUES (?,?,?,?, 'admin', ?)",
                (compte_id, f"{compte_id}@service.local", "!", "Admin (service)", _maintenant()))


def version_compte(compte_id: str) -> int | None:
    """Version de révocation courante d'un compte (None si le compte n'existe pas)."""
    with _conn() as c:
        r = c.execute("SELECT jeton_version FROM comptes WHERE id=?", (compte_id,)).fetchone()
    return r["jeton_version"] if r else None


def _hash_compte(compte_id: str) -> str | None:
    with _conn() as c:
        r = c.execute("SELECT mot_de_passe FROM comptes WHERE id=?", (compte_id,)).fetchone()
    return r["mot_de_passe"] if r else None


def changer_mot_de_passe(compte_id: str, nouveau_hache: str) -> int | None:
    """Remplace le mot de passe ET incrémente la version → invalide toutes les sessions
    existantes (y compris celles d'un appareil volé). Renvoie la nouvelle version."""
    with _conn() as c:
        cur = c.execute("UPDATE comptes SET mot_de_passe=?, jeton_version=jeton_version+1 WHERE id=?",
                        (nouveau_hache, compte_id))
        if cur.rowcount == 0:
            return None
        return c.execute("SELECT jeton_version FROM comptes WHERE id=?", (compte_id,)).fetchone()[0]


def deconnecter_partout(compte_id: str) -> int | None:
    """Incrémente la version → invalide toutes les sessions. Renvoie la nouvelle version."""
    with _conn() as c:
        cur = c.execute("UPDATE comptes SET jeton_version=jeton_version+1 WHERE id=?", (compte_id,))
        if cur.rowcount == 0:
            return None
        return c.execute("SELECT jeton_version FROM comptes WHERE id=?", (compte_id,)).fetchone()[0]


# ── Garde d'appartenance (cœur de l'isolation) ───────────────────
def _possede(c: sqlite3.Connection, compte_id: str, restaurant_id: str) -> bool:
    r = c.execute("SELECT 1 FROM restaurants WHERE id=? AND compte_id=?",
                  (restaurant_id, compte_id)).fetchone()
    return r is not None


# ── Restaurants ──────────────────────────────────────────────────
def creer_restaurant(compte_id: str, nom: str, devise: str = "EUR", tva_taux: float = 10.0) -> dict:
    rid = _id()
    with _conn() as c:
        c.execute("INSERT INTO restaurants (id, compte_id, nom, devise, tva_taux, cree_le) "
                  "VALUES (?,?,?,?,?,?)",
                  (rid, compte_id, nom.strip() or "Mon restaurant", devise or "EUR",
                   max(0.0, float(tva_taux)), _maintenant()))
    return {"id": rid, "nom": nom.strip() or "Mon restaurant", "devise": devise or "EUR",
            "tva_taux": max(0.0, float(tva_taux))}


def _resto_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    if "pin_requis" in r.keys():
        d["pin_requis"] = bool(r["pin_requis"])
    return d


def lister_restaurants(compte_id: str) -> list:
    with _conn() as c:
        rows = c.execute("SELECT id, nom, devise, tva_taux, pin_requis, cree_le FROM restaurants "
                         "WHERE compte_id=? ORDER BY cree_le", (compte_id,)).fetchall()
    return [_resto_dict(r) for r in rows]


def lister_tous_restaurants() -> list:
    """Tous les restaurants connus de la brique (id, nom, devise, TVA), tous comptes
    confondus. Réservé au CHEMIN DE SERVICE (clé opérateur RESTAURANT_KEY = même frontière
    de confiance que le tableau de bord) : permet à l'assistant de DÉCOUVRIR les ids des
    restaurants sans qu'on les lui fournisse (S103)."""
    with _conn() as c:
        rows = c.execute("SELECT id, nom, devise, tva_taux, pin_requis, cree_le FROM restaurants "
                         "ORDER BY cree_le").fetchall()
    return [_resto_dict(r) for r in rows]


def lire_restaurant(compte_id: str, restaurant_id: str) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT id, nom, devise, tva_taux, pin_requis, cree_le FROM restaurants "
                      "WHERE id=?", (restaurant_id,)).fetchone()
    return _resto_dict(r) if r else None


def maj_restaurant(compte_id: str, restaurant_id: str, champs: dict) -> dict | None:
    r = lire_restaurant(compte_id, restaurant_id)
    if not r:
        return None
    nom = champs.get("nom")
    devise = champs.get("devise")
    tva = champs.get("tva_taux")
    pin = champs.get("pin_requis")
    with _conn() as c:
        c.execute("UPDATE restaurants SET nom=?, devise=?, tva_taux=?, pin_requis=? "
                  "WHERE id=? AND compte_id=?",
                  (str(nom).strip() or r["nom"] if nom is not None else r["nom"],
                   (devise or r["devise"]) if devise is not None else r["devise"],
                   max(0.0, float(tva)) if tva is not None else r["tva_taux"],
                   (1 if pin else 0) if pin is not None else (1 if r["pin_requis"] else 0),
                   restaurant_id, compte_id))
    return lire_restaurant(compte_id, restaurant_id)


def restaurant_public(restaurant_id: str) -> dict | None:
    """Infos publiques d'un resto (nom, devise, TVA, code requis) — sans compte, pour le client."""
    with _conn() as c:
        r = c.execute("SELECT id, nom, devise, tva_taux, pin_requis FROM restaurants WHERE id=?",
                      (restaurant_id,)).fetchone()
    return _resto_dict(r) if r else None


# ── Branchement du rail de paiement (S166) ───────────────────────
def definir_rail_compte(compte_id: str, restaurant_id: str, rail_compte_id: str) -> bool:
    """Rattache le compte connecté du rail (brique paiements) au restaurant. Cloisonné :
    n'agit que sur un resto que le compte POSSÈDE (sinon False, resto d'autrui invisible)."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return False
        c.execute("UPDATE restaurants SET rail_compte_id=? WHERE id=? AND compte_id=?",
                  (rail_compte_id, restaurant_id, compte_id))
    return True


def rail_compte_de(restaurant_id: str) -> str | None:
    """Compte connecté du rail pour ce restaurant, ou None (rail non activé). Non scopé :
    sert le chemin CLIENT de `/t/{code}/payer` (le code de table est la capability)."""
    with _conn() as c:
        r = c.execute("SELECT rail_compte_id FROM restaurants WHERE id=?",
                      (restaurant_id,)).fetchone()
    return r["rail_compte_id"] if r and r["rail_compte_id"] else None


def compte_du_restaurant(restaurant_id: str) -> str | None:
    """Le compte PROPRIÉTAIRE d'un restaurant (ou None s'il n'existe pas).

    Sert le chemin de SERVICE (capacités du Cœur, clé de service) : on dérive le compte
    depuis le seul restaurant_id pour réutiliser les fonctions cloisonnées par compte
    sans que l'appelant ait à connaître le propriétaire. Le cloisonnement reste réel :
    chaque écriture passe ensuite par `compte_id` exact via `_possede`."""
    with _conn() as c:
        r = c.execute("SELECT compte_id FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    return r["compte_id"] if r else None


# ── Tables (+ QR) ────────────────────────────────────────────────
def _numeroter_tables(c: sqlite3.Connection) -> None:
    """Donne un numéro interne aux tables qui n'en ont pas (bases d'avant S276), dans l'ordre de
    création, puis cale le compteur du restaurant. Idempotent : ne touche jamais un numéro posé."""
    restos = [r[0] for r in c.execute(
        "SELECT DISTINCT restaurant_id FROM tables WHERE numero_interne IS NULL")]
    for rid in restos:
        pose = c.execute("SELECT COALESCE(MAX(numero_interne), 0) FROM tables WHERE restaurant_id=?",
                         (rid,)).fetchone()[0]
        for (tid,) in c.execute("SELECT id FROM tables WHERE restaurant_id=? AND numero_interne IS NULL "
                                "ORDER BY cree_le, rowid", (rid,)).fetchall():
            pose += 1
            c.execute("UPDATE tables SET numero_interne=? WHERE id=?", (pose, tid))
        c.execute("UPDATE restaurants SET prochain_numero_table=? WHERE id=? AND "
                  "(prochain_numero_table IS NULL OR prochain_numero_table<=?)", (pose + 1, rid, pose))


def creer_table(compte_id: str, restaurant_id: str, numero: str = "", forme: str | None = None,
                places: int | None = None, x=None, y=None) -> dict | None:
    """Crée une table. `numero_interne` est alloué ATOMIQUEMENT (même transaction que l'insertion)
    et ne change plus jamais. `numero` est le NOM affiché ; vide → le numéro interne."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT prochain_numero_table FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
        interne = r["prochain_numero_table"] or (c.execute(
            "SELECT COALESCE(MAX(numero_interne), 0) FROM tables WHERE restaurant_id=?",
            (restaurant_id,)).fetchone()[0] + 1)
        c.execute("UPDATE restaurants SET prochain_numero_table=? WHERE id=?", (interne + 1, restaurant_id))
        nom = str(numero or "").strip() or str(interne)
        forme_n = domaine.normaliser_forme(forme)
        nb = domaine.PLACES_PAR_DEFAUT[forme_n] if places is None else max(1, min(30, int(places)))
        px, py = domaine.borner_pct(x), domaine.borner_pct(y)
        if px is None or py is None:
            px = py = None                       # sans position complète : table non placée
        tid, code = _id(), _code_table()
        c.execute("INSERT INTO tables (id, restaurant_id, numero, code, cree_le, numero_interne, "
                  "forme, places, x, y) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (tid, restaurant_id, nom, code, _maintenant(), interne, forme_n, nb, px, py))
    return {"id": tid, "restaurant_id": restaurant_id, "numero": nom, "numero_interne": interne,
            "code": code, "forme": forme_n, "places": nb, "x": px, "y": py}


def lister_tables(compte_id: str, restaurant_id: str) -> list | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        rows = c.execute("SELECT id, numero, numero_interne, code, cree_le FROM tables WHERE restaurant_id=? "
                         "ORDER BY cree_le", (restaurant_id,)).fetchall()
    return [dict(r) for r in rows]


def table_par_code(code: str) -> dict | None:
    """Résout une table via son CODE (capability du QR). Sert les routes client publiques."""
    with _conn() as c:
        r = c.execute("SELECT id, restaurant_id, numero, code, session_courante FROM tables "
                      "WHERE code=?", (code,)).fetchone()
    return dict(r) if r else None


def _session_table(c: sqlite3.Connection, table_id: str) -> int:
    r = c.execute("SELECT session_courante FROM tables WHERE id=?", (table_id,)).fetchone()
    return r["session_courante"] if r else 1


def session_de_table(table_id: str) -> domaine.SessionDeTable | None:
    """Charge l'agrégat `SessionDeTable` (numéro de session courante + PIN) — None si la
    table n'existe pas. Source unique de l'état « démarrée / ouverte » pour la couche API."""
    with _conn() as c:
        r = c.execute("SELECT session_courante, code_pin FROM tables WHERE id=?",
                      (table_id,)).fetchone()
    if not r:
        return None
    return domaine.SessionDeTable(
        table_id=table_id, numero=r["session_courante"],
        code_pin=r["code_pin"] if "code_pin" in r.keys() else None)


def demarrer_session(table_id: str) -> dict | None:
    """DÉMARRE la session courante d'une table en posant un PIN (le 1er appareil « ouvre » la
    tablée). Idempotent côté identité : si déjà démarrée, ne RÉVÈLE PAS le PIN (un 2e appareil
    doit le REJOINDRE, pas le redécouvrir) → {nouveau:False}. Sinon génère+stocke le PIN et le
    renvoie → {nouveau:True, pin}. None si la table n'existe pas."""
    with _conn() as c:
        r = c.execute("SELECT session_courante, code_pin FROM tables WHERE id=?",
                      (table_id,)).fetchone()
        if not r:
            return None
        if r["code_pin"]:
            return {"nouveau": False, "session_id": r["session_courante"]}
        pin = _nouveau_pin()
        c.execute("UPDATE tables SET code_pin=? WHERE id=?", (pin, table_id))
    return {"nouveau": True, "session_id": r["session_courante"], "pin": pin}


def rejoindre_session(table_id: str, pin: str | None) -> dict | None:
    """Vérifie le PIN pour REJOINDRE la session courante d'une table. Délègue la règle au
    domaine pur (`SessionDeTable.autorise` : table ouverte ⇒ OK, sinon PIN à temps constant).
    Renvoie {session_id} si autorisé, None sinon (fail-closed)."""
    s = session_de_table(table_id)
    if not s or not s.autorise(pin):
        return None
    return {"session_id": s.numero}


def nommer_session(table_id: str, nom: str) -> str | None:
    """Donne (ou retire) un nom RIGOLO à la tablée en cours (« Les Gloutons ») — S85.

    Le nom est borné (60 car.) ; un nom vide RETIRE le surnom (None en base). C'est un
    souvenir de session, effacé à la clôture comme le PIN. Renvoie le nom normalisé tel
    qu'enregistré (chaîne vide si retiré), ou None si la table n'existe pas."""
    nom = (nom or "").strip()[:60]
    with _conn() as c:
        cur = c.execute("UPDATE tables SET nom_session=? WHERE id=?", (nom or None, table_id))
        if cur.rowcount == 0:
            return None
    return nom


def nom_session_courant(table_id: str) -> str:
    """Surnom de la tablée en cours (chaîne vide si aucun / table inconnue)."""
    with _conn() as c:
        r = c.execute("SELECT nom_session FROM tables WHERE id=?", (table_id,)).fetchone()
    return (r["nom_session"] or "") if r and "nom_session" in r.keys() else ""


def supprimer_table(compte_id: str, restaurant_id: str, table_id: str) -> bool:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return False
        cur = c.execute("DELETE FROM tables WHERE id=? AND restaurant_id=?", (table_id, restaurant_id))
    return cur.rowcount > 0


# ── Plats (la carte) ─────────────────────────────────────────────
def _normaliser_formats(formats) -> list:
    """Nettoie une liste de formats → [{taille:str, prix_cents:int>=0}], sans doublon de taille.

    Tolère prix en euros (float) via la clé `prix` ; ignore les entrées sans taille. Vide = []
    (= plat à prix unique). C'est la source de vérité du prix quand la liste est non vide."""
    out, vues = [], set()
    for f in formats or []:
        if not isinstance(f, dict):
            continue
        taille = str(f.get("taille") or "").strip()
        if not taille or taille.lower() in vues:
            continue
        if f.get("prix_cents") is not None:
            try:
                prix = max(0, int(f["prix_cents"]))
            except (TypeError, ValueError):
                continue
        elif f.get("prix") is not None:
            try:
                prix = max(0, round(float(str(f["prix"]).replace(",", ".")) * 100))
            except (TypeError, ValueError):
                continue
        else:
            continue
        vues.add(taille.lower())
        entree = {"taille": taille[:40], "prix_cents": prix}
        prep = _normaliser_prep(f.get("prep_min"))          # S282d : temps propre à cette taille
        if prep:
            entree["prep_min"] = prep
        out.append(entree)
    return out


def _formats_de(r: sqlite3.Row) -> list:
    if "formats" not in r.keys():
        return []
    try:
        return _normaliser_formats(json.loads(r["formats"] or "[]"))
    except (ValueError, TypeError):
        return []


def _normaliser_stock(v):
    """Stock d'un plat : None ou '' = illimité ; sinon entier borné à >= 0."""
    if v is None or v == "":
        return None
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        return None


def _plat_dict(r: sqlite3.Row) -> dict:
    stock = r["stock"] if "stock" in r.keys() else None
    return {"id": r["id"], "nom": r["nom"], "description": r["description"],
            "prix_cents": r["prix_cents"], "photo": r["photo"],
            "categorie": (r["categorie"] or "") if "categorie" in r.keys() else "",
            "formats": _formats_de(r),
            "stock": stock, "epuise": stock is not None and stock <= 0,
            "station": (r["station"] if "station" in r.keys() else None) or "cuisine",
            "service": (r["service"] if "service" in r.keys() else None) or "plat",
            "disponible": bool(r["disponible"]), "plat_du_jour": bool(r["plat_du_jour"]),
            "ordre": r["ordre"],
            "prep_min": r["prep_min"] if "prep_min" in r.keys() else None}


def _normaliser_prep(v) -> int | None:
    """Minutes de préparation d'UNE portion : 1 à 240 ; vide/invalide = None (réglage général)."""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= 240 else None


def creer_plat(compte_id: str, restaurant_id: str, nom: str, description: str = "",
               prix_cents: int = 0, photo: str = "", plat_du_jour: bool = False,
               categorie: str = "", formats=None, stock=None,
               station: str = "", service: str = "", prep_min=None) -> dict | None:
    prep_min = _normaliser_prep(prep_min)
    station = domaine.normaliser_station(station, categorie)
    service = domaine.normaliser_service(service, categorie)
    formats = _normaliser_formats(formats)
    stock = _normaliser_stock(stock)
    # Avec des formats, le prix de carte = « à partir de » (le moins cher).
    if formats:
        prix_cents = min(f["prix_cents"] for f in formats)
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        pid = _id()
        ordre = (c.execute("SELECT COALESCE(MAX(ordre), 0) + 1 FROM plats WHERE restaurant_id=?",
                           (restaurant_id,)).fetchone()[0])
        c.execute("""INSERT INTO plats (id, restaurant_id, nom, description, prix_cents, photo,
                     categorie, formats, stock, station, service, disponible, plat_du_jour,
                     ordre, cree_le, prep_min) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (pid, restaurant_id, nom.strip() or "Plat", description.strip(),
                   max(0, int(prix_cents)), photo.strip(), (categorie or "").strip(),
                   json.dumps(formats, ensure_ascii=False), stock, station, service,
                   1, 1 if plat_du_jour else 0, ordre, _maintenant(), prep_min))
        r = c.execute("SELECT * FROM plats WHERE id=?", (pid,)).fetchone()
    return _plat_dict(r)


def lister_plats(compte_id: str, restaurant_id: str) -> list | None:
    """Carte COMPLÈTE (vue restaurateur) — y compris les plats indisponibles."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        rows = c.execute("SELECT * FROM plats WHERE restaurant_id=? ORDER BY ordre, cree_le",
                         (restaurant_id,)).fetchall()
    return [_plat_dict(r) for r in rows]


def carte_publique(restaurant_id: str) -> list:
    """Carte vue par le CLIENT : uniquement les plats commandables. Un plat sort de la carte
    s'il est marqué indisponible (bascule manuelle) OU si son stock est épuisé (= 0) ; le
    stock NULL (illimité) ne filtre jamais."""
    with _conn() as c:
        rows = c.execute("SELECT * FROM plats WHERE restaurant_id=? AND disponible=1 "
                         "AND (stock IS NULL OR stock > 0) "
                         "ORDER BY categorie, plat_du_jour DESC, ordre, cree_le",
                         (restaurant_id,)).fetchall()
    return [_plat_dict(r) for r in rows]


def maj_plat(compte_id: str, restaurant_id: str, plat_id: str, champs: dict) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT * FROM plats WHERE id=? AND restaurant_id=?",
                      (plat_id, restaurant_id)).fetchone()
        if not r:
            return None
        d = _plat_dict(r)
        if "nom" in champs and champs["nom"] is not None:
            d["nom"] = str(champs["nom"]).strip() or d["nom"]
        if "description" in champs and champs["description"] is not None:
            d["description"] = str(champs["description"]).strip()
        if "prix_cents" in champs and champs["prix_cents"] is not None:
            d["prix_cents"] = max(0, int(champs["prix_cents"]))
        if "photo" in champs and champs["photo"] is not None:
            d["photo"] = str(champs["photo"]).strip()
        if "categorie" in champs and champs["categorie"] is not None:
            d["categorie"] = str(champs["categorie"]).strip()
        if "disponible" in champs and champs["disponible"] is not None:
            d["disponible"] = bool(champs["disponible"])
        if "plat_du_jour" in champs and champs["plat_du_jour"] is not None:
            d["plat_du_jour"] = bool(champs["plat_du_jour"])
        if "formats" in champs and champs["formats"] is not None:
            d["formats"] = _normaliser_formats(champs["formats"])
            if d["formats"]:                       # prix de carte = « à partir de »
                d["prix_cents"] = min(f["prix_cents"] for f in d["formats"])
        if "station" in champs and champs["station"] is not None:
            d["station"] = domaine.normaliser_station(champs["station"], d["categorie"])
        if "service" in champs and champs["service"] is not None:
            d["service"] = domaine.normaliser_service(champs["service"], d["categorie"])
        # Stock : présent dans `champs` ⇒ on l'applique, y compris None (= réappro illimité).
        if "prep_min" in champs:
            d["prep_min"] = _normaliser_prep(champs["prep_min"])
        if "stock" in champs:
            d["stock"] = _normaliser_stock(champs["stock"])
            d["epuise"] = d["stock"] is not None and d["stock"] <= 0
        c.execute("""UPDATE plats SET nom=?, description=?, prix_cents=?, photo=?,
                     categorie=?, formats=?, stock=?, station=?, service=?, disponible=?,
                     plat_du_jour=?, prep_min=? WHERE id=? AND restaurant_id=?""",
                  (d["nom"], d["description"], d["prix_cents"], d["photo"], d["categorie"],
                   json.dumps(d["formats"], ensure_ascii=False), d["stock"],
                   d["station"], d["service"],
                   1 if d["disponible"] else 0, 1 if d["plat_du_jour"] else 0,
                   d["prep_min"], plat_id, restaurant_id))
    return d


def supprimer_plat(compte_id: str, restaurant_id: str, plat_id: str) -> bool:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return False
        cur = c.execute("DELETE FROM plats WHERE id=? AND restaurant_id=?", (plat_id, restaurant_id))
        c.execute("DELETE FROM recettes WHERE plat_id=?", (plat_id,))
    return cur.rowcount > 0


def reordonner_plats(compte_id: str, restaurant_id: str, ids: list[str]) -> list | None:
    """Fixe l'ordre d'affichage des plats (S104 cliquer-déposer). `ids` = la nouvelle
    suite des id de plats ; chaque plat reçoit `ordre = son rang`. Les plats absents de
    `ids` (filtrés, hors page…) ne sont PAS touchés. Renvoie la carte rangée, ou None si
    le restaurant n'appartient pas au compte."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        for rang, pid in enumerate(ids):
            c.execute("UPDATE plats SET ordre=? WHERE id=? AND restaurant_id=?",
                      (rang, pid, restaurant_id))
        rows = c.execute("SELECT * FROM plats WHERE restaurant_id=? ORDER BY ordre, cree_le",
                         (restaurant_id,)).fetchall()
    return [_plat_dict(r) for r in rows]


# ── Commandes (côté client : créées via le code de table) ────────
def _consommer_recette(c: sqlite3.Connection, restaurant_id: str, plat_id: str, q: int,
                       ref: str) -> None:
    """Décompte les PRODUITS de la recette du plat (quantité × portions) et trace chaque
    mouvement. Sert l'approvisionnement uniquement : n'influence jamais la disponibilité d'un plat."""
    for rc in c.execute("SELECT produit_id, quantite FROM recettes WHERE plat_id=?",
                        (plat_id,)).fetchall():
        d = round(rc["quantite"] * q, 4)
        c.execute("UPDATE produits SET stock = ROUND(stock - ?, 4) WHERE id=? AND restaurant_id=?",
                  (d, rc["produit_id"], restaurant_id))
        c.execute("INSERT INTO mouvements (id, restaurant_id, produit_id, delta, motif, ref, cree_le) "
                  "VALUES (?,?,?,?,?,?,?)", (_id(), restaurant_id, rc["produit_id"], -d, "vente",
                                            ref, _maintenant()))


def _ligne_depuis_item(c: sqlite3.Connection, restaurant_id: str, item: dict,
                       ruptures: list[str]) -> dict | None:
    """Transforme un item de panier en LIGNE (snapshot prix+nom), en décomptant le stock
    ATOMIQUEMENT. Retourne None si le plat est indisponible / hors resto / en rupture.

    Décompte : `UPDATE … SET stock=stock-q WHERE stock>=q` ⇒ jamais de survente, même en
    commandes simultanées (rowcount==0 ⇒ on saute la ligne, fail-closed). Les plats tombés
    à 0 sont collectés dans `ruptures` (pour rafraîchir la carte de toutes les tables)."""
    r = c.execute("SELECT * FROM plats WHERE id=? AND restaurant_id=? AND disponible=1",
                  (item.get("plat_id"), restaurant_id)).fetchone()
    if not r:
        return None
    q = max(1, int(item.get("quantite", 1)))
    cur = c.execute(
        "UPDATE plats SET stock = stock - ? "
        "WHERE id=? AND restaurant_id=? AND (stock IS NULL OR stock >= ?)",
        (q, r["id"], restaurant_id, q))
    if cur.rowcount == 0:
        return None
    reste = c.execute("SELECT stock FROM plats WHERE id=?", (r["id"],)).fetchone()["stock"]
    if reste is not None and reste <= 0 and r["id"] not in ruptures:
        ruptures.append(r["id"])
    ligne_id = _id()
    _consommer_recette(c, restaurant_id, r["id"], q, ligne_id)
    nom_plat, prix = r["nom"], r["prix_cents"]
    formats = _formats_de(r)
    if formats:                                # plat à formats → résoudre la taille choisie
        voulu = str(item.get("format") or "").strip().lower()
        choisi = next((f for f in formats if f["taille"].lower() == voulu), formats[0])
        nom_plat = f'{r["nom"]} ({choisi["taille"]})'
        prix = choisi["prix_cents"]
    return {"id": ligne_id, "plat_id": r["id"], "nom_plat": nom_plat, "prix_cents": prix,
            "quantite": q, "notes": (item.get("notes") or "").strip(),
            "station": (r["station"] or "cuisine"), "service": (r["service"] or "plat")}


def creer_commandes(restaurant_id: str, table_id: str, plats: list,
                    convive_defaut: str = "") -> dict | None:
    """Crée UNE commande PAR convive depuis un panier multi-convive (S81 « pour qui »).

    `plats` = [{plat_id, quantite, format?, convive?, notes?}]. Chaque ligne peut porter son
    propre `convive` (choisi à l'ajout sur le téléphone) ; sinon on retombe sur
    `convive_defaut`. Le groupage par convive est délégué au domaine PUR
    (`domaine.grouper_par_convive`), puis on matérialise une commande par groupe — la cuisine
    et l'addition restent organisées par personne, comme avant.

    Tout le lot est traité dans UNE SEULE transaction : le stock est décompté atomiquement
    pour CHAQUE ligne (anti-survente, fail-closed), donc deux convives ne peuvent pas
    sur-vendre le dernier plat. Retourne {commandes:[…], ruptures:[plat_id]} ou None si rien
    n'a pu être commandé (panier vide / tout indisponible)."""
    ruptures: list[str] = []
    commandes: list[dict] = []
    with _conn() as c:
        session_id = _session_table(c, table_id)
        for convive, items in domaine.grouper_par_convive(plats, convive_defaut):
            lignes = [l for it in items
                      if (l := _ligne_depuis_item(c, restaurant_id, it, ruptures))]
            if not lignes:
                continue
            # S267 : une commande PAR station (cuisine / bar) — chaque écran ne voit que ses
            # lignes et son statut « prête » est indépendant ; l'addition reste par convive.
            for station in domaine.STATIONS:
                sel = [l for l in lignes if l["station"] == station]
                if not sel:
                    continue
                cmd_id = _id()
                c.execute("INSERT INTO commandes (id, restaurant_id, table_id, session_id, "
                          "convive, statut, cree_le, station) VALUES (?,?,?,?,?,?,?,?)",
                          (cmd_id, restaurant_id, table_id, session_id, convive, "en_cuisine",
                           _maintenant(), station))
                for l in sel:
                    c.execute("INSERT INTO lignes (id, commande_id, plat_id, nom_plat, "
                              "prix_cents, quantite, notes) VALUES (?,?,?,?,?,?,?)",
                              (l["id"], cmd_id, l["plat_id"], l["nom_plat"], l["prix_cents"],
                               l["quantite"], l["notes"]))
                commandes.append({"id": cmd_id, "convive": convive, "statut": "en_cuisine",
                                  "station": station, "lignes": sel,
                                  "total_cents": sum(l["prix_cents"] * l["quantite"] for l in sel)})
    if not commandes:
        return None
    return {"commandes": commandes, "ruptures": ruptures}


def creer_commande(restaurant_id: str, table_id: str, convive: str, plats: list) -> dict | None:
    """Crée une commande pour UN convive (compat : tout le panier sous le même convive).

    Conserve l'API mono-convive d'avant S81. Délègue à `creer_commandes` (qui gère le
    multi-convive « pour qui » par ligne). Retourne la commande créée enrichie de `ruptures`,
    ou None si rien n'a pu être commandé."""
    res = creer_commandes(restaurant_id, table_id, plats, convive)
    if not res:
        return None
    cmd = res["commandes"][0]
    cmd["ruptures"] = res["ruptures"]
    return cmd


def _lignes_de(c: sqlite3.Connection, cmd_id: str) -> list:
    rows = c.execute("SELECT l.id, l.plat_id, l.nom_plat, l.prix_cents, l.quantite, l.notes, "
                     "COALESCE(p.service, 'plat') AS service "
                     "FROM lignes l LEFT JOIN plats p ON p.id = l.plat_id "
                     "WHERE l.commande_id=?", (cmd_id,)).fetchall()
    return [dict(r) for r in rows]


def lister_commandes_cuisine(compte_id: str, restaurant_id: str, actives_seulement: bool = True,
                             station: str = "") -> list | None:
    """File cuisine ou bar (vue restaurateur). Par défaut, masque les commandes déjà servies.
    `station` (cuisine|bar) filtre ; vide = toutes les stations. Les commandes d'une vente à
    emporter/livrée n'apparaissent qu'une fois la vente PAYÉE (jamais en attente/annulée)."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        sql = ("SELECT c.* FROM commandes c LEFT JOIN ventes v ON v.id = c.vente_id "
               "WHERE c.restaurant_id=? AND (c.vente_id IS NULL OR "
               "v.statut IN ('en_preparation','prete','en_livraison'))")
        params = [restaurant_id]
        if station in domaine.STATIONS:
            sql += " AND c.station=?"
            params.append(station)
        if actives_seulement:
            sql += " AND c.statut != 'servie'"
        sql += " ORDER BY c.cree_le"
        rows = c.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = {"id": r["id"], "table_id": r["table_id"], "convive": r["convive"],
                 "statut": r["statut"], "cree_le": r["cree_le"], "station": r["station"],
                 "origine": "table", "lignes": _lignes_de(c, r["id"])}
            if r["vente_id"]:
                v = c.execute("SELECT numero, mode, client_nom, pret_pour FROM ventes WHERE id=?",
                              (r["vente_id"],)).fetchone()
                d.update({"origine": v["mode"], "vente_id": r["vente_id"],
                          "table_numero": ("🛵" if v["mode"] == "livraison" else "🥡") + f" #{v['numero']}",
                          "client": v["client_nom"], "pret_pour": v["pret_pour"]})
            else:
                t = c.execute("SELECT numero FROM tables WHERE id=?", (r["table_id"],)).fetchone()
                d["table_numero"] = t["numero"] if t else "?"
            out.append(d)
    return out


def maj_statut_commande(compte_id: str, restaurant_id: str, commande_id: str, statut: str,
                        station: str = "") -> dict | str | None:
    """`station` non vide : verrou (cuisinier/barman) → "autre_station" si la commande
    appartient à une autre station."""
    if statut not in ("en_cuisine", "prete", "servie"):
        return None
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        if station:
            cr = c.execute("SELECT station FROM commandes WHERE id=? AND restaurant_id=?",
                           (commande_id, restaurant_id)).fetchone()
            if cr and cr["station"] != station:
                return "autre_station"
        cur = c.execute("UPDATE commandes SET statut=? WHERE id=? AND restaurant_id=?",
                        (statut, commande_id, restaurant_id))
        if cur.rowcount == 0:
            return None
        r = c.execute("SELECT * FROM commandes WHERE id=?", (commande_id,)).fetchone()
        if r["vente_id"]:
            _recalculer_statut_vente(c, r["vente_id"])
    return {"id": r["id"], "statut": r["statut"], "convive": r["convive"], "table_id": r["table_id"]}


def supprimer_commande(compte_id: str, restaurant_id: str, commande_id: str) -> dict | None:
    """Annule une commande DÉJÀ envoyée en cuisine (erreur de saisie, annulation client) — S85.

    Réservé au STAFF (cloisonné fail-closed par compte propriétaire). « Retrait simple de
    l'addition » : la commande et ses lignes sont effacées → elles sortent de la file cuisine
    ET de l'addition. Le stock N'EST PAS recrédité (choix produit assumé) et aucune trace
    d'annulation n'est conservée. Renvoie {commande_id, table_id} (pour rafraîchir les écrans)
    ou None si la commande est introuvable / hors du restaurant du compte."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT table_id, vente_id FROM commandes WHERE id=? AND restaurant_id=?",
                      (commande_id, restaurant_id)).fetchone()
        if not r or r["vente_id"]:
            # Une commande d'emporter/livraison est PAYÉE : on ne l'efface pas en douce, on
            # passe par le statut « annulée » de la vente (traçable, remboursement à faire).
            return None
        c.execute("DELETE FROM lignes WHERE commande_id=?", (commande_id,))
        c.execute("DELETE FROM commandes WHERE id=?", (commande_id,))
    return {"commande_id": commande_id, "table_id": r["table_id"]}


# ── Addition partagée (état d'une table) ─────────────────────────
def _ventilation_tva(ttc_cents: int, taux: float) -> dict:
    """Décompose un montant TTC en HT + TVA (les prix de carte sont TTC, usage resto FR)."""
    if taux <= 0:
        return {"ht_cents": ttc_cents, "tva_cents": 0, "tva_taux": taux}
    ht = round(ttc_cents / (1 + taux / 100.0))
    return {"ht_cents": ht, "tva_cents": ttc_cents - ht, "tva_taux": taux}


def etat_table(restaurant_id: str, table_id: str) -> dict:
    """État d'addition de la table pour sa SESSION COURANTE : par convive (dû/payé/reste),
    total table, ventilation TVA et pourboires. Une clôture ouvre une nouvelle session →
    la table repart vierge pour le groupe suivant (les anciennes sessions sont archivées).

    « dû » = somme des lignes du convive ; « payé » = somme de ses paiements (mock/espèces) ;
    « reste » = dû − payé borné à 0. Sert le client ET la tablette resto, en temps réel."""
    with _conn() as c:
        session_id = _session_table(c, table_id)
        tva_taux = (c.execute("SELECT tva_taux FROM restaurants WHERE id=?",
                              (restaurant_id,)).fetchone() or [10.0])[0]
        _tr = c.execute("SELECT nom_session FROM tables WHERE id=?", (table_id,)).fetchone()
        nom_session = (_tr["nom_session"] or "") if _tr and "nom_session" in _tr.keys() else ""
        cmds = c.execute("SELECT id, convive FROM commandes WHERE table_id=? AND restaurant_id=? "
                         "AND session_id=?", (table_id, restaurant_id, session_id)).fetchall()
        du: dict[str, int] = {}
        details: dict[str, list] = {}
        for cmd in cmds:
            conv = cmd["convive"]
            for l in _lignes_de(c, cmd["id"]):
                du[conv] = du.get(conv, 0) + l["prix_cents"] * l["quantite"]
                details.setdefault(conv, []).append(
                    {"nom_plat": l["nom_plat"], "prix_cents": l["prix_cents"],
                     "quantite": l["quantite"], "notes": l.get("notes") or ""})
        paye: dict[str, int] = {}
        pourb: dict[str, int] = {}
        moyens: dict[str, str] = {}
        for p in c.execute("SELECT convive, montant_cents, pourboire_cents, moyen FROM paiements "
                           "WHERE table_id=? AND session_id=?", (table_id, session_id)).fetchall():
            paye[p["convive"]] = paye.get(p["convive"], 0) + p["montant_cents"]
            pourb[p["convive"]] = pourb.get(p["convive"], 0) + p["pourboire_cents"]
            moyens[p["convive"]] = p["moyen"]

    convives = []
    for nom in sorted(set(du) | set(paye)):
        d, p = du.get(nom, 0), paye.get(nom, 0)
        # « réglé » : plus rien dû ET au moins un mouvement (a consommé OU a contribué) — un
        # contributeur (partage égal / montant libre, dû=0 mais payé>0) n'est PAS « en attente ».
        convives.append({"convive": nom, "du_cents": d, "paye_cents": p,
                         "reste_cents": max(0, d - p), "regle": p >= d and (d > 0 or p > 0),
                         "pourboire_cents": pourb.get(nom, 0),
                         "moyen": moyens.get(nom, ""), "details": details.get(nom, [])})
    total = sum(c2["du_cents"] for c2 in convives)
    regle = sum(c2["paye_cents"] for c2 in convives)
    pourboire = sum(c2["pourboire_cents"] for c2 in convives)
    return {"table_id": table_id, "session_id": session_id, "convives": convives,
            "nom_session": nom_session,
            "total_cents": total, "paye_cents": regle, "reste_cents": max(0, total - regle),
            "pourboire_cents": pourboire, "tva": _ventilation_tva(total, tva_taux)}


def prevoir_paiement(restaurant_id: str, table_id: str, convive: str, mode: str = "part",
                     parts: int = 0, montant_cents: int = 0) -> tuple[str, int]:
    """Calcule, SANS rien enregistrer, ce qu'un paiement encaisserait : (payeur normalisé,
    montant borné au reste global). Extrait la logique de `enregistrer_paiement` pour que le
    branchement du RAIL (S166) sache combien charger AVANT d'écrire le paiement local, sans
    dupliquer la règle anti-surpaiement. 0 → rien à encaisser."""
    convive = domaine.Convive.normaliser(convive)   # jamais de payeur anonyme « vide »
    etat = etat_table(restaurant_id, table_id)
    part = next((c for c in etat["convives"] if c["convive"] == convive), None)
    a_encaisser = domaine.montant_a_encaisser(
        etat["reste_cents"], mode,
        du_convive_cents=(part["reste_cents"] if part else 0),
        total_cents=etat["total_cents"], parts=parts, montant_cents=montant_cents)
    return convive, a_encaisser


def enregistrer_paiement(restaurant_id: str, table_id: str, convive: str, moyen: str,
                         pourboire_cents: int = 0, mode: str = "part",
                         parts: int = 0, montant_cents: int = 0) -> dict | None:
    """Encaisse un paiement par `moyen` (« mock » ou « rail » en ligne / « especes » au comptoir),
    avec un pourboire optionnel, selon le `mode` de RÉPARTITION (S83) :

    - `part`  : règle le reste dû PROPRE au convive (« chacun ses plats », défaut historique) ;
    - `egal`  : règle une part d'un partage ÉGAL du total en `parts` personnes (« on divise à 4 ») ;
    - `libre` : règle un `montant_cents` ARBITRAIRE choisi par le payeur (« je mets 30 € »).

    Quel que soit le mode, le montant est recalculé SERVEUR (jamais soumis par le client) et
    TOUJOURS borné au reste GLOBAL de la table (`montant_a_encaisser`) → impossible de se
    sur-créditer ni d'encaisser plus que ce que la table doit. Idempotent par construction :
    si plus rien n'est dû (ou saisie vide), renvoie None. Le pourboire (≥ 0) reste un extra,
    hors « reste dû ». `convive` = le PAYEUR (porte le paiement, pour le ticket)."""
    if moyen not in ("mock", "especes", "rail"):
        return None
    pourboire_cents = max(0, int(pourboire_cents or 0))
    convive, a_encaisser = prevoir_paiement(restaurant_id, table_id, convive, mode, parts, montant_cents)
    if a_encaisser <= 0:
        return None
    with _conn() as c:
        session_id = _session_table(c, table_id)
        c.execute("INSERT INTO paiements (id, restaurant_id, table_id, session_id, convive, "
                  "montant_cents, pourboire_cents, moyen, regle_le) VALUES (?,?,?,?,?,?,?,?,?)",
                  (_id(), restaurant_id, table_id, session_id, convive, a_encaisser,
                   pourboire_cents, moyen, _maintenant()))
        _caisse_apres_paiement(c, restaurant_id, table_id, session_id)    # S281
    return {"convive": convive, "montant_cents": a_encaisser, "mode": mode,
            "pourboire_cents": pourboire_cents, "moyen": moyen}


def encaissements_en_ligne(restaurant_id: str, depuis_iso: str, avant_iso: str) -> list[dict]:
    """Encaissements par carte (moyen « rail ») réglés entre deux instants UTC : paiements de
    table + ventes emporter/livraison payées et non annulées. Base du relevé de frais (S278)."""
    with _conn() as c:
        tab = [{"date": r["regle_le"], "origine": "table", "reference": r["table_id"],
                "brut_cents": r["montant_cents"] + r["pourboire_cents"]}
               for r in c.execute("SELECT table_id, montant_cents, pourboire_cents, regle_le FROM paiements "
                                  "WHERE restaurant_id=? AND moyen='rail' AND regle_le>=? AND regle_le<?",
                                  (restaurant_id, depuis_iso, avant_iso)).fetchall()]
        ven = [{"date": r["paye_le"], "origine": "vente", "reference": f"#{r['numero']}",
                "brut_cents": r["total_cents"]}
               for r in c.execute("SELECT numero, total_cents, paye_le FROM ventes WHERE restaurant_id=? "
                                  "AND moyen='rail' AND statut!='annulee' AND paye_le>=? AND paye_le<?",
                                  (restaurant_id, depuis_iso, avant_iso)).fetchall()]
        pen = [{"date": r["penalite_le"], "origine": "penalite", "reference": f"{r['date']} {r['nom']}",
                "brut_cents": r["penalite_cents"]}
               for r in c.execute("SELECT date, nom, penalite_cents, penalite_le FROM reservations "
                                  "WHERE restaurant_id=? AND penalite_statut='debitee' "
                                  "AND penalite_le>=? AND penalite_le<?",
                                  (restaurant_id, depuis_iso, avant_iso)).fetchall()]
    return sorted(tab + ven + pen, key=lambda x: x["date"])


def lister_tickets(compte_id: str, restaurant_id: str, limite: int = 50) -> list | None:
    """Historique des tickets archivés (clôtures), récents d'abord. Pour la compta du resto."""
    import json as _json
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        rows = c.execute("SELECT id, table_id, numero, session_id, donnees, cloture_le FROM tickets "
                         "WHERE restaurant_id=? ORDER BY cloture_le DESC LIMIT ?",
                         (restaurant_id, max(1, int(limite)))).fetchall()
    return [{"id": r["id"], "table_id": r["table_id"], "table_numero": r["numero"],
             "session_id": r["session_id"], "etat": _json.loads(r["donnees"]),
             "cloture_le": r["cloture_le"]} for r in rows]


def cloturer_table(compte_id: str, restaurant_id: str, table_id: str, force: bool = False) -> dict | None:
    """Clôt la session courante d'une table → archive un TICKET et ouvre une session vierge.

    Refuse si le reste à payer n'est pas nul, SAUF `force` (ex. départ sans payer assumé
    par le resto). Marque les commandes de la session comme servies (sortent de la cuisine).
    Renvoie le ticket archivé, ou None si table absente / reste dû sans force."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        t = c.execute("SELECT id, numero, session_courante FROM tables WHERE id=? AND restaurant_id=?",
                      (table_id, restaurant_id)).fetchone()
        if not t:
            return None
    etat = etat_table(restaurant_id, table_id)
    if etat["reste_cents"] > 0 and not force:
        return None
    if not etat["convives"]:
        return None      # rien à clôturer (table vide)
    import json as _json
    ticket = {"id": _id(), "table_numero": t["numero"], "session_id": t["session_courante"],
              "etat": etat, "cloture_le": _maintenant()}
    with _conn() as c:
        c.execute("INSERT INTO tickets (id, restaurant_id, table_id, session_id, numero, donnees, cloture_le) "
                  "VALUES (?,?,?,?,?,?,?)",
                  (ticket["id"], restaurant_id, table_id, t["session_courante"], t["numero"],
                   _json.dumps(ticket["etat"], ensure_ascii=False), ticket["cloture_le"]))
        # Les commandes de la session quittent la file cuisine, et la table repart vierge.
        c.execute("UPDATE commandes SET statut='servie' WHERE table_id=? AND session_id=?",
                  (table_id, t["session_courante"]))
        _caisse_cloture(c, restaurant_id, table_id, t["session_courante"])   # S281
        # Nouvelle session + PIN et surnom effacés : le groupe suivant repart d'une table
        # « ouverte » et sans nom (les anciens jetons d'adhésion, liés à l'ancien numéro,
        # sont désormais invalides).
        c.execute("DELETE FROM badges_table WHERE table_id=?", (table_id,))
        c.execute("UPDATE tables SET session_courante=session_courante+1, code_pin=NULL, "
                  "nom_session=NULL, appel=NULL, appel_le=NULL WHERE id=?", (table_id,))
    return ticket


# ── Avis clients ─────────────────────────────────────────────────
def enregistrer_avis(restaurant_id: str, table_id: str, convive: str, note,
                     commentaire: str = "") -> dict | None:
    """Enregistre l'avis d'un convive pour la SESSION COURANTE de sa table (note 1–5 +
    commentaire optionnel). La note est validée par le domaine (`normaliser_note`) :
    None/hors bornes → refus (renvoie None). **Un avis par (table, session, convive)** :
    re-soumettre REMPLACE le sien (le client corrige son avis sur la même visite), jamais
    de doublon. Le convive vide est normalisé (jamais d'avis anonyme « cassé »)."""
    note = domaine.normaliser_note(note)
    if note is None:
        return None
    convive = domaine.Convive.normaliser(convive)
    commentaire = (commentaire or "").strip()[:1000]      # borne défensive
    with _conn() as c:
        session_id = _session_table(c, table_id)
        # Upsert par visite : on remplace l'avis existant du convive pour cette session.
        c.execute("DELETE FROM avis WHERE table_id=? AND session_id=? AND convive=?",
                  (table_id, session_id, convive))
        c.execute("INSERT INTO avis (id, restaurant_id, table_id, session_id, convive, note, "
                  "commentaire, cree_le) VALUES (?,?,?,?,?,?,?,?)",
                  (_id(), restaurant_id, table_id, session_id, convive, note,
                   commentaire, _maintenant()))
    return {"convive": convive, "note": note, "commentaire": commentaire}


def resume_avis(compte_id: str, restaurant_id: str, limite: int = 50) -> dict | None:
    """Synthèse des avis d'un restaurant pour son propriétaire (cloisonné fail-closed) :
    moyenne (1 décimale), nombre total, et les derniers avis (récents d'abord). None si le
    compte ne possède pas ce restaurant."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        notes = [r["note"] for r in c.execute(
            "SELECT note FROM avis WHERE restaurant_id=?", (restaurant_id,)).fetchall()]
        rows = c.execute("SELECT convive, note, commentaire, cree_le FROM avis WHERE restaurant_id=? "
                         "ORDER BY cree_le DESC LIMIT ?",
                         (restaurant_id, max(1, int(limite)))).fetchall()
    return {"moyenne": domaine.moyenne_notes(notes), "nombre": len(notes),
            "avis": [{"convive": r["convive"], "note": r["note"],
                      "commentaire": r["commentaire"] or "", "cree_le": r["cree_le"]} for r in rows]}


# ── Équipe (S268) ────────────────────────────────────────────────
def _membre_dict(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "restaurant_id": r["restaurant_id"], "nom": r["nom"],
            "role": r["role"], "actif": bool(r["actif"])}


def creer_membre(compte_id: str, restaurant_id: str, nom: str, role: str, code_hache: str) -> dict | None:
    """Ajoute un membre d'équipe (réservé au propriétaire). None si resto d'autrui ;
    ValueError si rôle invalide / nom vide / nom déjà pris."""
    nom = (nom or "").strip()
    if role not in domaine.ROLES_EQUIPE or not nom:
        raise ValueError("Rôle ou nom invalide.")
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        mid = _id()
        try:
            c.execute("INSERT INTO membres (id, restaurant_id, nom, role, code_hache, cree_le) "
                      "VALUES (?,?,?,?,?,?)", (mid, restaurant_id, nom, role, code_hache, _maintenant()))
        except sqlite3.IntegrityError:
            raise ValueError("Ce nom est déjà pris dans l'équipe.")
        r = c.execute("SELECT * FROM membres WHERE id=?", (mid,)).fetchone()
    return _membre_dict(r)


def lister_membres(compte_id: str, restaurant_id: str) -> list | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        rows = c.execute("SELECT * FROM membres WHERE restaurant_id=? ORDER BY cree_le",
                         (restaurant_id,)).fetchall()
    return [_membre_dict(r) for r in rows]


def maj_membre(compte_id: str, restaurant_id: str, membre_id: str, role: str | None = None,
               actif: bool | None = None, code_hache: str | None = None) -> dict | None:
    """Change rôle / activation / code. Tout changement de sécurité (code, désactivation,
    rôle) incrémente la version → les anciens jetons du membre sont invalidés."""
    if role is not None and role not in domaine.ROLES_EQUIPE:
        raise ValueError("Rôle invalide.")
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT * FROM membres WHERE id=? AND restaurant_id=?",
                      (membre_id, restaurant_id)).fetchone()
        if not r:
            return None
        c.execute("UPDATE membres SET role=?, actif=?, code_hache=?, jeton_version=jeton_version+1 "
                  "WHERE id=?", (role or r["role"], r["actif"] if actif is None else int(bool(actif)),
                                 code_hache or r["code_hache"], membre_id))
        r = c.execute("SELECT * FROM membres WHERE id=?", (membre_id,)).fetchone()
    return _membre_dict(r)


def supprimer_membre(compte_id: str, restaurant_id: str, membre_id: str) -> bool:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return False
        return c.execute("DELETE FROM membres WHERE id=? AND restaurant_id=?",
                         (membre_id, restaurant_id)).rowcount > 0


def membre_par_id(membre_id: str) -> dict | None:
    """Pour valider un jeton d'équipe : membre + version + actif (+ propriétaire du resto)."""
    with _conn() as c:
        r = c.execute("SELECT m.*, r.compte_id AS proprietaire FROM membres m "
                      "JOIN restaurants r ON r.id = m.restaurant_id WHERE m.id=?",
                      (membre_id,)).fetchone()
    return dict(r) if r else None


def membre_pour_connexion(restaurant_id: str, nom: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM membres WHERE restaurant_id=? AND nom=? COLLATE NOCASE",
                      (restaurant_id, (nom or "").strip())).fetchone()
    return dict(r) if r else None


# ── Plan de salle (S269) ─────────────────────────────────────────
def plan_de_salle(compte_id: str, restaurant_id: str) -> list | None:
    """Les tables avec leur position, forme, places, STATUT calculé et appel en cours."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        tables = c.execute("SELECT * FROM tables WHERE restaurant_id=? ORDER BY cree_le",
                           (restaurant_id,)).fetchall()
        sortie = []
        for t in tables:
            cmds = c.execute("SELECT statut FROM commandes WHERE table_id=? AND session_id=?",
                             (t["id"], t["session_courante"])).fetchall()
            sortie.append((t, len(cmds), sum(1 for k in cmds if k["statut"] == "en_cuisine")))
    out = []
    for t, nb, attente in sortie:
        etat = etat_table(restaurant_id, t["id"]) if nb else {"total_cents": 0, "reste_cents": 0}
        out.append({"id": t["id"], "numero": t["numero"], "numero_interne": t["numero_interne"],
                    "code": t["code"],
                    "x": t["x"], "y": t["y"], "forme": t["forme"] or "carree",
                    "places": t["places"] or 4, "appel": t["appel"], "appel_le": t["appel_le"],
                    "total_cents": etat["total_cents"], "reste_cents": etat["reste_cents"],
                    "statut": domaine.statut_table(nb, attente, etat["total_cents"],
                                                   etat["reste_cents"], t["appel"])})
    return out


def maj_table_plan(compte_id: str, restaurant_id: str, table_id: str, champs: dict) -> dict | None:
    """Positionne / configure une table (x, y en %, forme, places, numero). Patron seulement."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        t = c.execute("SELECT * FROM tables WHERE id=? AND restaurant_id=?",
                      (table_id, restaurant_id)).fetchone()
        if not t:
            return None
        x, y = t["x"], t["y"]
        if "x" in champs or "y" in champs:
            x, y = domaine.borner_pct(champs.get("x")), domaine.borner_pct(champs.get("y"))
            if x is None or y is None:
                x = y = None                     # retirer du plan
        forme = domaine.normaliser_forme(champs["forme"]) if champs.get("forme") else (t["forme"] or "carree")
        places = t["places"] or 4
        if champs.get("places") is not None:
            places = max(1, min(30, int(champs["places"])))
        numero = (str(champs["numero"]).strip() or t["numero"]) if champs.get("numero") is not None else t["numero"]
        c.execute("UPDATE tables SET x=?, y=?, forme=?, places=?, numero=? WHERE id=?",
                  (x, y, forme, places, numero, table_id))
    return {"id": table_id, "x": x, "y": y, "forme": forme, "places": places, "numero": numero}


def poser_appel(table_id: str, motif: str) -> dict | None:
    """Le client appelle le serveur / demande l'addition (session courante). Idempotent."""
    if motif not in domaine.APPELS:
        return None
    with _conn() as c:
        t = c.execute("SELECT id, restaurant_id, numero FROM tables WHERE id=?", (table_id,)).fetchone()
        if not t:
            return None
        c.execute("UPDATE tables SET appel=?, appel_le=? WHERE id=?", (motif, _maintenant(), table_id))
    return {"table_id": t["id"], "restaurant_id": t["restaurant_id"], "numero": t["numero"], "appel": motif}


def acquitter_appel(compte_id: str, restaurant_id: str, table_id: str) -> bool:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return False
        return c.execute("UPDATE tables SET appel=NULL, appel_le=NULL WHERE id=? AND restaurant_id=?",
                         (table_id, restaurant_id)).rowcount > 0


# ── Ventes à emporter / en livraison (S270) ──────────────────────
class _Refus(Exception):
    """Refus métier levé DANS une transaction pour tout annuler (stock compris)."""

    def __init__(self, message: str, ruptures: list[str] | None = None):
        super().__init__(message)
        self.message, self.ruptures = message, ruptures or []


DELAI_ATTENTE_PAIEMENT_MIN = 15
GRACE_RAIL_MIN = 10      # marge laissée au réconciliateur pour annuler un paiement carte ouvert


def _cfg_depuis_ligne(r) -> dict:
    try:
        brut = json.loads(r["vente_cfg"] or "{}")
    except (ValueError, TypeError):
        brut = {}
    return vd.normaliser_config(brut)


def config_vente_publique(restaurant_id: str) -> dict | None:
    """Réglages d'un resto sans contrôle de compte (lecture serveur pour la page client)."""
    with _conn() as c:
        r = c.execute("SELECT nom, devise, vente_cfg FROM restaurants WHERE id=?",
                      (restaurant_id,)).fetchone()
    if not r:
        return None
    return {"nom": r["nom"], "devise": r["devise"], "cfg": _cfg_depuis_ligne(r)}


def config_vente(compte_id: str, restaurant_id: str) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT vente_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    return _cfg_depuis_ligne(r)


def enregistrer_config_vente(compte_id: str, restaurant_id: str, cfg: dict) -> dict | None:
    """Enregistre des réglages DÉJÀ normalisés (et géocodés) par l'appelant."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        c.execute("UPDATE restaurants SET vente_cfg=? WHERE id=?",
                  (json.dumps(cfg, ensure_ascii=False), restaurant_id))
    return cfg


def _restituer_stock(c: sqlite3.Connection, vente_id: str) -> None:
    """Rend au stock les unités réservées par une vente jamais payée, puis efface ses
    commandes (elles n'ont jamais été vues de la cuisine)."""
    for cmd in c.execute("SELECT id FROM commandes WHERE vente_id=?", (vente_id,)).fetchall():
        for l in c.execute("SELECT plat_id, quantite FROM lignes WHERE commande_id=?",
                           (cmd["id"],)).fetchall():
            if l["plat_id"]:
                c.execute("UPDATE plats SET stock = stock + ? WHERE id=? AND stock IS NOT NULL",
                          (l["quantite"], l["plat_id"]))
        for l in c.execute("SELECT id FROM lignes WHERE commande_id=?", (cmd["id"],)).fetchall():
            for m in c.execute("SELECT id, produit_id, delta FROM mouvements WHERE ref=?",
                               (l["id"],)).fetchall():
                c.execute("UPDATE produits SET stock = ROUND(stock - ?, 4) WHERE id=?", (m["delta"], m["produit_id"]))
                c.execute("DELETE FROM mouvements WHERE id=?", (m["id"],))
        c.execute("DELETE FROM lignes WHERE commande_id=?", (cmd["id"],))
    c.execute("DELETE FROM commandes WHERE vente_id=?", (vente_id,))


def _purger_ventes_expirees(c: sqlite3.Connection, restaurant_id: str) -> None:
    """Une vente restée « en attente de paiement » trop longtemps (client parti, plantage)
    libère son stock : sinon un panier abandonné bloquerait des plats indéfiniment."""
    limite = (datetime.now(timezone.utc)
              - timedelta(minutes=DELAI_ATTENTE_PAIEMENT_MIN)).isoformat()
    # Une vente à paiement CARTE ouvert n'expire pas ici : c'est le réconciliateur qui l'annule
    # (en annulant d'abord le paiement du rail, sinon un client lent pourrait payer une commande
    # déjà supprimée). Filet de sécurité : au-delà de la grâce, on l'annule quand même.
    grace = (datetime.now(timezone.utc)
             - timedelta(minutes=DELAI_ATTENTE_PAIEMENT_MIN + GRACE_RAIL_MIN)).isoformat()
    for v in c.execute("SELECT id FROM ventes WHERE restaurant_id=? AND "
                       "statut='attente_paiement' AND ((rail_paiement_id IS NULL AND cree_le < ?) "
                       "OR (rail_paiement_id IS NOT NULL AND cree_le < ?))",
                       (restaurant_id, limite, grace)).fetchall():
        _restituer_stock(c, v["id"])
        c.execute("UPDATE ventes SET statut='annulee', maj_le=? WHERE id=?", (_maintenant(), v["id"]))


def _anonymiser_ventes_anciennes(c: sqlite3.Connection, restaurant_id: str) -> None:
    """RGPD : une vente TERMINÉE ou ANNULÉE depuis plus de `retention_jours` perd nom, téléphone,
    adresse, position et notes (y compris le prénom recopié dans ses commandes). Montants,
    lignes et statut restent : la comptabilité n'est pas touchée. Idempotent."""
    r = c.execute("SELECT vente_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    if not r:
        return
    jours = _cfg_depuis_ligne(r)["retention_jours"]
    limite = (datetime.now(timezone.utc) - timedelta(days=jours)).isoformat()
    ids = [v["id"] for v in c.execute(
        "SELECT id FROM ventes WHERE restaurant_id=? AND statut IN ('terminee','annulee') "
        "AND maj_le < ? AND (client_nom != '' OR client_tel != '' OR COALESCE(adresse,'') != '' "
        "OR COALESCE(notes,'') != '' OR lat IS NOT NULL)", (restaurant_id, limite)).fetchall()]
    for vid in ids:
        c.execute("UPDATE ventes SET client_nom='', client_tel='', adresse='', notes='', "
                  "lat=NULL, lon=NULL WHERE id=?", (vid,))
        c.execute("UPDATE commandes SET convive='' WHERE vente_id=?", (vid,))


def reserver_vente(restaurant_id: str, cfg: dict, ouvert: bool, mode: str, client_nom: str,
                   client_tel: str, adresse: str, position: dict | None, distance_km: float | None,
                   pret_pour: str, notes: str, items: list) -> dict:
    """Réserve une vente : décompte le stock ATOMIQUEMENT (anti-survente) et crée la vente en
    « attente_paiement » avec ses commandes cuisine/bar — le tout en UNE transaction.
    TOUT-OU-RIEN : si un plat manque ou si le minimum n'est pas atteint, rien n'est écrit.
    Lève `_Refus` (message client + plats en rupture) ; renvoie la vente sinon."""
    ruptures: list[str] = []
    with _conn() as c:
        _purger_ventes_expirees(c, restaurant_id)
        _anonymiser_ventes_anciennes(c, restaurant_id)
        lignes = []
        for it in items:
            l = _ligne_depuis_item(c, restaurant_id, it, ruptures)
            if l is None:
                raise _Refus("Un plat n'est plus disponible dans la quantité demandée.",
                             [str(it.get("plat_id"))])
            lignes.append(l)
        # Un plat tombé à 0 par NOTRE commande n'est pas une erreur : `ruptures` ne sert qu'à
        # rafraîchir les cartes ; l'échec d'une ligne est traité ci-dessus.
        sous_total = sum(l["prix_cents"] * l["quantite"] for l in lignes)
        motif = vd.verifier_vente(cfg, mode, sous_total, ouvert)
        if motif:
            raise _Refus(motif)
        totaux = vd.calculer_totaux(cfg, mode, sous_total)
        numero = (c.execute("SELECT COALESCE(MAX(numero),0)+1 AS n FROM ventes WHERE restaurant_id=?",
                            (restaurant_id,)).fetchone()["n"])
        vid, code, maintenant = _id(), secrets.token_urlsafe(16), _maintenant()
        c.execute("INSERT INTO ventes (id, restaurant_id, numero, code_suivi, mode, statut, "
                  "client_nom, client_tel, adresse, lat, lon, distance_km, pret_pour, notes, "
                  "sous_total_cents, frais_cents, total_cents, cree_le, maj_le) "
                  "VALUES (?,?,?,?,?, 'attente_paiement', ?,?,?,?,?,?,?,?, ?,?,?,?,?)",
                  (vid, restaurant_id, numero, code, mode, client_nom, client_tel,
                   adresse if mode == "livraison" else "",
                   (position or {}).get("lat"), (position or {}).get("lon"), distance_km,
                   pret_pour, notes, totaux["sous_total_cents"], totaux["frais_cents"],
                   totaux["total_cents"], maintenant, maintenant))
        for station in domaine.STATIONS:
            sel = [l for l in lignes if l["station"] == station]
            if not sel:
                continue
            cmd_id = _id()
            c.execute("INSERT INTO commandes (id, restaurant_id, table_id, session_id, convive, "
                      "statut, cree_le, station, vente_id) VALUES (?,?,?,?,?,?,?,?,?)",
                      (cmd_id, restaurant_id, "", 0, client_nom, "en_cuisine", maintenant,
                       station, vid))
            for l in sel:
                c.execute("INSERT INTO lignes (id, commande_id, plat_id, nom_plat, prix_cents, "
                          "quantite, notes) VALUES (?,?,?,?,?,?,?)",
                          (l["id"], cmd_id, l["plat_id"], l["nom_plat"], l["prix_cents"],
                           l["quantite"], l["notes"]))
    return {"id": vid, "numero": numero, "code_suivi": code, "mode": mode, **totaux,
            "ruptures": ruptures}


def confirmer_paiement_vente(vente_id: str, moyen: str) -> dict | None:
    """Paiement encaissé → la vente part en cuisine. None si la vente n'est plus « en
    attente » (annulée entre-temps par expiration) : l'appelant doit alors rembourser."""
    with _conn() as c:
        # « retrait » (S285) : rien n'est encaissé maintenant — paye_le reste vide jusqu'au retrait.
        cur = c.execute("UPDATE ventes SET statut='en_preparation', moyen=?, paye_le=?, maj_le=? "
                        "WHERE id=? AND statut='attente_paiement'",
                        (moyen, None if moyen == "retrait" else _maintenant(), _maintenant(), vente_id))
        if cur.rowcount == 0:
            return None
    return vente_par_id(vente_id)


def abandonner_vente(vente_id: str) -> None:
    """Paiement refusé / rail en échec : on rend le stock et on annule la vente."""
    with _conn() as c:
        r = c.execute("SELECT statut FROM ventes WHERE id=?", (vente_id,)).fetchone()
        if r and r["statut"] == "attente_paiement":
            _restituer_stock(c, vente_id)
            c.execute("UPDATE ventes SET statut='annulee', maj_le=? WHERE id=?",
                      (_maintenant(), vente_id))


def _vente_dict(c: sqlite3.Connection, r, complet: bool) -> dict:
    d = {"id": r["id"], "numero": r["numero"], "mode": r["mode"], "statut": r["statut"],
         "pret_pour": r["pret_pour"], "sous_total_cents": r["sous_total_cents"],
         "frais_cents": r["frais_cents"], "total_cents": r["total_cents"], "cree_le": r["cree_le"]}
    lignes = []
    for cmd in c.execute("SELECT id FROM commandes WHERE vente_id=?", (r["id"],)).fetchall():
        lignes += [{"nom_plat": l["nom_plat"], "quantite": l["quantite"],
                    "prix_cents": l["prix_cents"], "notes": l["notes"]}
                   for l in _lignes_de(c, cmd["id"])]
    d["lignes"] = lignes
    if complet:        # vue restaurateur : coordonnées du client
        d.update({"client_nom": r["client_nom"], "client_tel": r["client_tel"],
                  "adresse": r["adresse"], "distance_km": r["distance_km"],
                  "notes": r["notes"], "moyen": r["moyen"], "paye_le": r["paye_le"]})
    return d


def lier_paiement_vente(vente_id: str, rail_paiement_id: str) -> None:
    with _conn() as c:
        c.execute("UPDATE ventes SET rail_paiement_id=? WHERE id=? AND statut='attente_paiement'",
                  (rail_paiement_id, vente_id))


def vente_rail_par_code(restaurant_id: str, code: str) -> dict | None:
    """(id, statut, rail_paiement_id, cree_le) d'une vente par son code de suivi — pour confirmer
    son paiement carte. Le code est la capability du client ; rien d'autre n'est exposé."""
    with _conn() as c:
        r = c.execute("SELECT id, restaurant_id, statut, rail_paiement_id, cree_le FROM ventes "
                      "WHERE restaurant_id=? AND code_suivi=?", (restaurant_id, code)).fetchone()
    return dict(r) if r else None


def ventes_en_attente_rail() -> list[dict]:
    """Toutes les ventes dont le paiement carte est ouvert (pour le réconciliateur)."""
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, restaurant_id, statut, rail_paiement_id, cree_le FROM ventes "
            "WHERE statut='attente_paiement' AND rail_paiement_id IS NOT NULL").fetchall()]


def vente_expiree(cree_le: str) -> bool:
    limite = (datetime.now(timezone.utc) - timedelta(minutes=DELAI_ATTENTE_PAIEMENT_MIN)).isoformat()
    return (cree_le or "") < limite


# ── Paiements de table par carte en attente de confirmation (S275) ──
def creer_paiement_attente(restaurant_id: str, table_id: str, convive: str, mode: str, parts: int,
                           montant_demande_cents: int, pourboire_cents: int, charge_cents: int,
                           rail_paiement_id: str) -> str:
    pid = _id()
    with _conn() as c:
        c.execute("INSERT INTO paiements_attente (id, restaurant_id, table_id, convive, mode, parts, "
                  "montant_demande_cents, pourboire_cents, charge_cents, rail_paiement_id, cree_le) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, restaurant_id, table_id, convive, mode, int(parts or 0),
                   int(montant_demande_cents or 0), max(0, int(pourboire_cents or 0)),
                   int(charge_cents), rail_paiement_id, _maintenant()))
    return pid


def paiement_attente(attente_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM paiements_attente WHERE id=?", (attente_id,)).fetchone()
    return dict(r) if r else None


def paiements_attente_ouverts() -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM paiements_attente WHERE statut='attente'").fetchall()]


def _ingredients_par_plat(c, restaurant_id: str) -> dict:
    """Nombre d'ingrédients (lignes de recette) par plat — source : brique Stock (S271)."""
    return {r["plat_id"]: r["n"] for r in c.execute(
        "SELECT r.plat_id AS plat_id, COUNT(*) AS n FROM recettes r JOIN plats p ON p.id=r.plat_id "
        "WHERE p.restaurant_id=? GROUP BY r.plat_id", (restaurant_id,)).fetchall()}


def _minutes_ligne(cfg: dict, p, nom_plat: str, nb_ing: int) -> int:
    """Minutes d'UNE portion d'une ligne. La taille est lue dans le nom « Plat (Taille) »."""
    prep_format = None
    if p is not None:
        for f in _formats_de(p):
            if f.get("prep_min") and nom_plat.lower().endswith(f"({f['taille'].lower()})"):
                prep_format = f["prep_min"]
                break
    return ad_att.temps_portion(cfg, p["prep_min"] if p is not None else None, prep_format, nb_ing)


def charge_postes(restaurant_id: str, cfg: dict | None = None) -> dict:
    """Travail encore EN PRÉPARATION par poste (cuisine/bar) : commandes sur place ET ventes
    payées à emporter/livrer. Sans `cfg` : nombre de portions. Avec `cfg` d'attente : MINUTES
    (temps de la taille / du plat, sinon base + minutes par ingrédient de la recette — S282d)."""
    with _conn() as c:
        rows = c.execute(
            "SELECT cmd.station AS st, l.plat_id AS plat_id, l.nom_plat AS nom, l.quantite AS q "
            "FROM commandes cmd JOIN lignes l ON l.commande_id=cmd.id "
            "LEFT JOIN ventes v ON v.id=cmd.vente_id "
            "WHERE cmd.restaurant_id=? AND cmd.statut='en_cuisine' "
            "AND (cmd.vente_id IS NULL OR v.statut='en_preparation')", (restaurant_id,)).fetchall()
        out: dict = {}
        if cfg is None:
            for r in rows:
                out[r["st"]] = out.get(r["st"], 0) + int(r["q"] or 0)
            return out
        ings = _ingredients_par_plat(c, restaurant_id)
        plats = {p["id"]: p for p in c.execute("SELECT * FROM plats WHERE restaurant_id=?", (restaurant_id,))}
        for r in rows:
            p = plats.get(r["plat_id"])
            m = _minutes_ligne(cfg, p, r["nom"] or "", ings.get(r["plat_id"], 0))
            out[r["st"]] = out.get(r["st"], 0) + int(r["q"] or 0) * m
    return out


def portions_par_poste(restaurant_id: str, items: list[dict], cfg: dict | None = None) -> dict:
    """Travail d'une commande à venir, par poste. Sans `cfg` : portions ; avec : minutes."""
    out: dict = {}
    with _conn() as c:
        ings = _ingredients_par_plat(c, restaurant_id) if cfg is not None else {}
        for it in items:
            r = c.execute("SELECT * FROM plats WHERE id=? AND restaurant_id=?",
                          (it.get("plat_id"), restaurant_id)).fetchone()
            st = (r["station"] if r else None) or "cuisine"
            q = max(0, int(it.get("quantite") or 0))
            if cfg is None or r is None:
                poids = 1 if cfg is None else ad_att.temps_portion(cfg)
            else:
                nom = r["nom"]
                formats = _formats_de(r)
                if formats:
                    voulu = str(it.get("format") or "").strip().lower()
                    ch = next((f for f in formats if f["taille"].lower() == voulu), formats[0])
                    nom = f'{r["nom"]} ({ch["taille"]})'
                poids = _minutes_ligne(cfg, r, nom, ings.get(r["id"], 0))
            out[st] = out.get(st, 0) + q * poids
    return out


def config_attente(restaurant_id: str) -> dict:
    with _conn() as c:
        r = c.execute("SELECT attente_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    return _cfg_attente(r) if r else dict(ad_att.CFG_DEFAUT)


def _cfg_attente(r) -> dict:
    try:
        brut = json.loads(r["attente_cfg"] or "{}")
    except (ValueError, TypeError):
        brut = {}
    return ad_att.normaliser_config(brut)


def enregistrer_config_attente(compte_id: str, restaurant_id: str, brut: dict) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        base = _cfg_attente(c.execute("SELECT attente_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone())
        cfg = ad_att.normaliser_config(brut, base)
        c.execute("UPDATE restaurants SET attente_cfg=? WHERE id=?", (json.dumps(cfg), restaurant_id))
    return cfg


def restaurants_ids() -> list[str]:
    with _conn() as c:
        return [r["id"] for r in c.execute("SELECT id FROM restaurants").fetchall()]


def paiements_bloques(restaurant_id: str, minutes: int) -> list[dict]:
    """Paiements carte encore « en attente » depuis plus de `minutes` (client parti sans payer,
    ou rail en panne) — pour alerter le restaurateur (S277)."""
    limite = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    with _conn() as c:
        ventes = [{"type": "vente", "id": r["id"], "numero": r["numero"],
                   "montant_cents": r["total_cents"], "depuis": r["cree_le"]}
                  for r in c.execute(
                      "SELECT id, numero, total_cents, cree_le FROM ventes WHERE restaurant_id=? "
                      "AND statut='attente_paiement' AND rail_paiement_id IS NOT NULL AND cree_le<?",
                      (restaurant_id, limite)).fetchall()]
        tables = [{"type": "table", "id": r["id"], "table_id": r["table_id"],
                   "montant_cents": r["charge_cents"], "depuis": r["cree_le"]}
                  for r in c.execute(
                      "SELECT id, table_id, charge_cents, cree_le FROM paiements_attente "
                      "WHERE restaurant_id=? AND statut='attente' AND cree_le<?",
                      (restaurant_id, limite)).fetchall()]
    return ventes + tables


def clore_paiement_attente(attente_id: str, statut: str) -> bool:
    """Passe 'attente' → 'regle'/'annule', UNE seule fois (True pour le seul appel gagnant) :
    deux confirmations simultanées (client + réconciliateur) ne soldent jamais deux fois."""
    with _conn() as c:
        return c.execute("UPDATE paiements_attente SET statut=? WHERE id=? AND statut='attente'",
                         (statut, attente_id)).rowcount == 1


def vente_par_id(vente_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM ventes WHERE id=?", (vente_id,)).fetchone()
        return _vente_dict(c, r, True) if r else None


def vente_suivi(restaurant_id: str, code: str) -> dict | None:
    """Vue CLIENT d'une vente, par son code de suivi (capability) ET son restaurant. Rien
    d'autre n'est lisible : ni les autres ventes, ni le téléphone/l'adresse d'autrui."""
    with _conn() as c:
        r = c.execute("SELECT * FROM ventes WHERE restaurant_id=? AND code_suivi=?",
                      (restaurant_id, code)).fetchone()
        return _vente_dict(c, r, False) if r else None


def lister_ventes(compte_id: str, restaurant_id: str, actives_seulement: bool = True) -> list | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        _purger_ventes_expirees(c, restaurant_id)
        _anonymiser_ventes_anciennes(c, restaurant_id)
        sql = "SELECT * FROM ventes WHERE restaurant_id=? AND (paye_le IS NOT NULL OR moyen='retrait')"
        if actives_seulement:
            sql += " AND statut IN ('en_preparation','prete','en_livraison')"
        else:
            # Historique : aujourd'hui seulement (heure UTC), pour garder une liste lisible.
            sql += " AND cree_le >= ?"
        params = [restaurant_id] + ([] if actives_seulement else [_maintenant()[:10]])
        rows = c.execute(sql + " ORDER BY cree_le DESC LIMIT 200", params).fetchall()
        return [_vente_dict(c, r, True) for r in rows]


def maj_statut_vente(compte_id: str, restaurant_id: str, vente_id: str, statut: str) -> dict | None:
    """Transition manuelle (prête → en livraison → terminée, ou annulée). None si vente
    inconnue (ou d'un autre resto) ; lève ValueError si la transition n'est pas permise."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT * FROM ventes WHERE id=? AND restaurant_id=?",
                      (vente_id, restaurant_id)).fetchone()
        if not r:
            return None
        if not vd.transition_permise(r["statut"], statut, r["mode"]):
            raise ValueError(f"Transition impossible : {r['statut']} → {statut}.")
        c.execute("UPDATE ventes SET statut=?, maj_le=? WHERE id=?",
                  (statut, _maintenant(), vente_id))
        if statut == "terminee":     # la file cuisine/bar n'a plus à la montrer
            c.execute("UPDATE commandes SET statut='servie' WHERE vente_id=?", (vente_id,))
            # Payée au retrait : l'argent est encaissé à la remise de la commande.
            c.execute("UPDATE ventes SET paye_le=? WHERE id=? AND moyen='retrait' AND paye_le IS NULL",
                      (_maintenant(), vente_id))
        r = c.execute("SELECT * FROM ventes WHERE id=?", (vente_id,)).fetchone()
        return _vente_dict(c, r, True)


def _recalculer_statut_vente(c: sqlite3.Connection, vente_id: str) -> None:
    """Après un changement de statut d'une commande cuisine/bar : la vente passe « prête »
    quand toutes ses commandes le sont (et redevient « en préparation » si l'une est
    remise en cuisine). N'écrase jamais « en livraison » / « terminée » / « annulée »."""
    v = c.execute("SELECT statut FROM ventes WHERE id=?", (vente_id,)).fetchone()
    if not v or v["statut"] not in ("en_preparation", "prete"):
        return
    statuts = [x["statut"] for x in c.execute(
        "SELECT statut FROM commandes WHERE vente_id=?", (vente_id,)).fetchall()]
    nouveau = vd.statut_global(statuts)
    if nouveau != v["statut"]:
        c.execute("UPDATE ventes SET statut=?, maj_le=? WHERE id=?",
                  (nouveau, _maintenant(), vente_id))


# ── Réservations (S279a) ──────────────────────────────────────────
def _cfg_resa(r) -> dict:
    try:
        brut = json.loads(r["resa_cfg"] or "{}")
    except (ValueError, TypeError):
        brut = {}
    return rd.normaliser_config(brut)


def config_resa_publique(restaurant_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT nom, resa_cfg, vente_cfg FROM restaurants WHERE id=?",
                      (restaurant_id,)).fetchone()
    if not r:
        return None
    try:
        fuseau = json.loads(r["vente_cfg"] or "{}").get("fuseau")
    except (ValueError, TypeError):
        fuseau = None
    return {"nom": r["nom"], "cfg": _cfg_resa(r), "fuseau": fuseau or "Europe/Paris"}


def config_resa(compte_id: str, restaurant_id: str) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT resa_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    return _cfg_resa(r)


def enregistrer_config_resa(compte_id: str, restaurant_id: str, brut: dict) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        cfg = rd.normaliser_config(brut, _cfg_resa(
            c.execute("SELECT resa_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()))
        c.execute("UPDATE restaurants SET resa_cfg=? WHERE id=?",
                  (json.dumps(cfg, ensure_ascii=False), restaurant_id))
    return cfg


def _resa_dict(r, public: bool = False) -> dict:
    d = {"id": r["id"], "date": r["date"], "heure": r["heure"], "couverts": r["couverts"],
         "statut": r["statut"], "nom": r["nom"], "note": r["note"],
         "consentement_cents": r["consentement_cents"], "penalite_statut": r["penalite_statut"],
         "carte": bool(r["empreinte_id"])}
    if not public:
        d.update({"rappel_le": r["rappel_le"], "rappel_sms": r["rappel_sms"], "rappel_mail": r["rappel_mail"]})
        d.update({"telephone": r["telephone"], "email": r["email"], "cree_le": r["cree_le"],
                  "empreinte_id": r["empreinte_id"], "penalite_cents": r["penalite_cents"]})
    return d


def _expirer_attentes_carte(c: sqlite3.Connection) -> None:
    """Une réservation dont la carte n'a pas été enregistrée dans le délai rend sa place."""
    limite = (datetime.now(timezone.utc) - timedelta(minutes=rd.DELAI_ATTENTE_CARTE_MIN)).isoformat()
    c.execute("UPDATE reservations SET statut='expiree' WHERE statut='attente_carte' AND cree_le<?",
              (limite,))


def resas_a_rappeler(maintenant_fn) -> list[dict]:
    """Réservations confirmées dont le rappel est dû et pas encore pris. `maintenant_fn(fuseau)`
    donne l'heure locale du restaurant. Chaque élément porte nom du resto, cfg et résa complète."""
    sortie = []
    with _conn() as c:
        _expirer_attentes_carte(c)
        for rs in c.execute("SELECT id, nom, resa_cfg, vente_cfg FROM restaurants").fetchall():
            cfg = _cfg_resa(rs)
            if not (cfg["actif"] and cfg["rappel_h"]):
                continue
            try:
                fuseau = json.loads(rs["vente_cfg"] or "{}").get("fuseau")
            except (ValueError, TypeError):
                fuseau = None
            maintenant = maintenant_fn(fuseau or "Europe/Paris")
            jours = {maintenant.strftime("%Y-%m-%d"),
                     (maintenant + timedelta(hours=cfg["rappel_h"])).strftime("%Y-%m-%d")}
            for r in c.execute("SELECT * FROM reservations WHERE restaurant_id=? AND statut='confirmee' "
                               "AND rappel_le IS NULL AND date IN (%s)" % ",".join("?" * len(jours)),
                               (rs["id"], *sorted(jours))).fetchall():
                if rd.rappel_du(cfg, r["date"], r["heure"], maintenant):
                    sortie.append({"resto_nom": rs["nom"], "cfg": cfg, "resa": _resa_dict(r)
                                   | {"code": r["code"]}, "restaurant_id": rs["id"]})
    return sortie


def prendre_rappel(resa_id: str) -> bool:
    """Prend ATOMIQUEMENT le droit d'envoyer le rappel (une seule fois, même avec deux boucles)."""
    with _conn() as c:
        return c.execute("UPDATE reservations SET rappel_le=? WHERE id=? AND rappel_le IS NULL "
                         "AND statut='confirmee'", (_maintenant(), resa_id)).rowcount == 1


def noter_rappel(resa_id: str, sms: str, mail: str) -> None:
    with _conn() as c:
        c.execute("UPDATE reservations SET rappel_sms=?, rappel_mail=? WHERE id=?", (sms, mail, resa_id))


def resas_du_jour(restaurant_id: str, jour: str) -> list[dict]:
    with _conn() as c:
        _expirer_attentes_carte(c)
        return [_resa_dict(r) for r in c.execute(
            "SELECT * FROM reservations WHERE restaurant_id=? AND date=? ORDER BY heure, cree_le",
            (restaurant_id, jour)).fetchall()]


def creer_reservation(restaurant_id: str, cfg: dict, maintenant, nom: str, telephone: str,
                      email: str, jour: str, heure: str, couverts: int, note: str,
                      consentement_cents: int = 0) -> dict:
    """Crée la réservation APRÈS avoir revérifié la capacité dans la MÊME transaction verrouillée
    (deux clients simultanés sur le dernier créneau : un seul passe). Lève ValueError(raison)."""
    nom, telephone = (nom or "").strip()[:80], (telephone or "").strip()[:30]
    if not nom or len(re.sub(r"\D", "", telephone)) < 6:
        raise ValueError("Nom et téléphone valide requis.")
    code = secrets.token_urlsafe(9)
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        _expirer_attentes_carte(c)
        existantes = [_resa_dict(r) for r in c.execute(
            "SELECT * FROM reservations WHERE restaurant_id=? AND date=?",
            (restaurant_id, jour)).fetchall()]
        raison = rd.verifier(cfg, existantes, jour, heure, couverts, maintenant)
        if raison:
            c.execute("ROLLBACK")
            raise ValueError(raison)
        rid = _id()
        statut = "attente_carte" if consentement_cents > 0 else "confirmee"
        c.execute("INSERT INTO reservations (id, restaurant_id, code, nom, telephone, email, date, "
                  "heure, couverts, note, statut, consentement_cents, consentement_le, cree_le) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, restaurant_id, code, nom, telephone, (email or "").strip()[:120], jour,
                   heure, couverts, (note or "").strip()[:300], statut, int(consentement_cents),
                   _maintenant() if consentement_cents > 0 else None, _maintenant()))
        c.execute("COMMIT")
    finally:
        c.close()
    return {"id": rid, "code": code, "date": jour, "heure": heure, "couverts": couverts, "nom": nom,
            "statut": statut}


def resa_par_code(restaurant_id: str, code: str, complet: bool = False) -> dict | None:
    with _conn() as c:
        _expirer_attentes_carte(c)
        r = c.execute("SELECT * FROM reservations WHERE restaurant_id=? AND code=?",
                      (restaurant_id, code)).fetchone()
    return _resa_dict(r, public=not complet) if r else None


def resa_par_id(restaurant_id: str, resa_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM reservations WHERE restaurant_id=? AND id=?",
                      (restaurant_id, resa_id)).fetchone()
    return _resa_dict(r) if r else None


def lier_empreinte_resa(resa_id: str, empreinte_id: str) -> None:
    with _conn() as c:
        c.execute("UPDATE reservations SET empreinte_id=? WHERE id=?", (empreinte_id, resa_id))


def confirmer_resa_carte(resa_id: str) -> bool:
    """Carte enregistrée (relue au rail) → la réservation est confirmée. Atomique, idempotent."""
    with _conn() as c:
        return c.execute("UPDATE reservations SET statut='confirmee' WHERE id=? AND statut='attente_carte'",
                         (resa_id,)).rowcount == 1


def abandonner_resa_attente(resa_id: str) -> None:
    with _conn() as c:
        c.execute("UPDATE reservations SET statut='expiree' WHERE id=? AND statut='attente_carte'", (resa_id,))


def reserver_penalite(restaurant_id: str, resa_id: str) -> dict | None:
    """Prend ATOMIQUEMENT le droit de pénaliser (une fois) : no-show, carte liée, pas déjà tentée."""
    with _conn() as c:
        cur = c.execute("UPDATE reservations SET penalite_statut='en_cours' WHERE id=? AND restaurant_id=? "
                        "AND statut='no_show' AND empreinte_id IS NOT NULL AND consentement_cents>0 "
                        "AND penalite_statut IS NULL", (resa_id, restaurant_id))
        if cur.rowcount == 0:
            return None
    return resa_par_id(restaurant_id, resa_id)


def finir_penalite(resa_id: str, statut: str, cents: int = 0) -> None:
    """statut : 'debitee' | 'echouee' (redébitable : on remet à NULL) | 'abandonnee' (renoncement)."""
    with _conn() as c:
        if statut == "echouee":
            c.execute("UPDATE reservations SET penalite_statut=NULL WHERE id=?", (resa_id,))
        else:
            c.execute("UPDATE reservations SET penalite_statut=?, penalite_cents=?, penalite_le=? WHERE id=?",
                      (statut, int(cents), _maintenant(), resa_id))


def changer_statut_resa(restaurant_id: str, resa_id: str, statut: str) -> dict | None:
    """Passe une réservation à `statut`. Atomique et jamais depuis un état final (annulée, no-show)."""
    if statut not in rd.STATUTS:
        return None
    with _conn() as c:
        cur = c.execute("UPDATE reservations SET statut=?, annulee_le=CASE WHEN ?='annulee' THEN ? "
                        "ELSE annulee_le END WHERE id=? AND restaurant_id=? "
                        "AND statut IN ('confirmee','arrivee','attente_carte')",
                        (statut, statut, _maintenant(), resa_id, restaurant_id))
        if cur.rowcount == 0:
            return None
        r = c.execute("SELECT * FROM reservations WHERE id=?", (resa_id,)).fetchone()
    return _resa_dict(r)


def annuler_resa_par_code(restaurant_id: str, code: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT id, statut FROM reservations WHERE restaurant_id=? AND code=?",
                      (restaurant_id, code)).fetchone()
    if not r or r["statut"] not in ("confirmee", "attente_carte"):
        return None
    return changer_statut_resa(restaurant_id, r["id"], "annulee")


# ── S282 — lien d'avis Google ────────────────────────────────────
def _cfg_avis(r) -> dict:
    try:
        brut = json.loads(r["avis_cfg"] or "{}")
    except (ValueError, TypeError):
        brut = {}
    return ad.normaliser_config(brut)


def config_avis_publique(restaurant_id: str) -> dict:
    with _conn() as c:
        r = c.execute("SELECT avis_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    return _cfg_avis(r) if r else dict(ad.CFG_DEFAUT)


def config_avis(compte_id: str, restaurant_id: str) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        return _cfg_avis(c.execute("SELECT avis_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone())


def enregistrer_config_avis(compte_id: str, restaurant_id: str, brut: dict) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        base = _cfg_avis(c.execute("SELECT avis_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone())
        cfg = ad.normaliser_config(brut, base)
        c.execute("UPDATE restaurants SET avis_cfg=? WHERE id=?", (json.dumps(cfg), restaurant_id))
    return cfg


# ── S280 — fidélité ──────────────────────────────────────────────
def _cfg_fid(r) -> dict:
    try:
        brut = json.loads(r["fidelite_cfg"] or "{}")
    except (ValueError, TypeError):
        brut = {}
    return fd.normaliser_config(brut)


def config_fidelite_publique(restaurant_id: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT nom, fidelite_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    return {"nom": r["nom"], "cfg": _cfg_fid(r)} if r else None


def config_fidelite(compte_id: str, restaurant_id: str) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        return _cfg_fid(c.execute("SELECT fidelite_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone())


def enregistrer_config_fidelite(compte_id: str, restaurant_id: str, brut: dict) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        cfg = fd.normaliser_config(brut, _cfg_fid(
            c.execute("SELECT fidelite_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()))
        c.execute("UPDATE restaurants SET fidelite_cfg=? WHERE id=?",
                  (json.dumps(cfg, ensure_ascii=False), restaurant_id))
    return cfg


def _client_dict(r, complet: bool = True) -> dict:
    d = {"id": r["id"], "nom": r["nom"], "points": r["points"], "visites": r["visites"],
         "canal": r["canal"], "verifie": bool(r["verifie_le"])}
    if complet:
        d.update({"identifiant": r["identifiant"], "consentement_le": r["consentement_le"],
                  "cree_le": r["cree_le"]})
    else:
        d["identifiant_masque"] = fd.masquer(r["canal"], r["identifiant"])
    return d


def fid_preparer_code(restaurant_id: str, canal: str, identifiant: str, nom: str,
                      secret: bytes) -> tuple[str, str]:
    """Crée (ou retrouve) le client NON vérifié et lui prépare un code. Renvoie (client_id, code
    en clair — à envoyer, jamais stocké). Le consentement est horodaté au premier passage."""
    code = fd.nouveau_code()
    with _conn() as c:
        r = c.execute("SELECT id FROM clients_fidelite WHERE restaurant_id=? AND canal=? AND identifiant=?",
                      (restaurant_id, canal, identifiant)).fetchone()
        cid = r["id"] if r else _id()
        if not r:
            c.execute("INSERT INTO clients_fidelite (id, restaurant_id, canal, identifiant, nom, "
                      "consentement_le, cree_le) VALUES (?,?,?,?,?,?,?)",
                      (cid, restaurant_id, canal, identifiant, (nom or "").strip()[:60],
                       _maintenant(), _maintenant()))
        expire = (datetime.now(timezone.utc) + timedelta(minutes=fd.CODE_VALIDITE_MIN)).isoformat()
        c.execute("UPDATE clients_fidelite SET code_hash=?, code_expire_le=?, code_essais=0 WHERE id=?",
                  (fd.hacher_code(code, secret, cid), expire, cid))
    return cid, code


def fid_lier_badge(restaurant_id: str, email: str, nom: str, creer: bool) -> str | None:
    """Compte fidélité d'un e-mail déjà vérifié par la badgeuse. `creer` = la personne vient
    d'accepter pour CE restaurant ; sans accord ni compte existant : None."""
    email = email.strip().lower()
    with _conn() as c:
        r = c.execute("SELECT id, verifie_le FROM clients_fidelite WHERE restaurant_id=? AND canal='email' "
                      "AND identifiant=?", (restaurant_id, email)).fetchone()
        if r and r["verifie_le"]:
            return r["id"]
        if not creer:
            return None
        cid = r["id"] if r else _id()
        if not r:
            c.execute("INSERT INTO clients_fidelite (id, restaurant_id, canal, identifiant, nom, cree_le) "
                      "VALUES (?,?,'email',?,?,?)", (cid, restaurant_id, email, nom.strip()[:60], _maintenant()))
        c.execute("UPDATE clients_fidelite SET consentement_le=?, verifie_le=? WHERE id=?",
                  (_maintenant(), _maintenant(), cid))
    return cid


# ── Badge à la table (S291) ──────────────────────────────────────
def badge_convive(table_id: str, profil_id: str, nom: str, miens: list[str]) -> str:
    """Nom de convive d'un profil à cette table, stable pendant la visite. Un nom déjà pris par
    un AUTRE (badge ou commande de la session, hors prénoms tapés sur ce téléphone) est suffixé."""
    base = domaine.Convive.normaliser(nom)
    with _conn() as c:
        session = _session_table(c, table_id)
        deja = c.execute("SELECT convive FROM badges_table WHERE table_id=? AND session_id=? AND profil_id=?",
                         (table_id, session, profil_id)).fetchone()
        if deja:
            return deja["convive"]
        badges = {r[0].lower() for r in c.execute(
            "SELECT convive FROM badges_table WHERE table_id=? AND session_id=?", (table_id, session))}
        tapes = {(r[0] or "").lower() for r in c.execute(
            "SELECT convive FROM commandes WHERE table_id=? AND session_id=?", (table_id, session))}
        pris = badges | (tapes - {domaine.Convive.normaliser(m).lower() for m in miens})
        convive, n = base, 1
        while convive.lower() in pris:
            n += 1
            convive = f"{base} {n}"
        c.execute("INSERT INTO badges_table (table_id, session_id, profil_id, convive) VALUES (?,?,?,?)",
                  (table_id, session, profil_id, convive))
    return convive


def convives_badges(table_id: str) -> tuple[int, set[str]]:
    """(session courante, noms en minuscules réservés par un badge à cette table)."""
    with _conn() as c:
        session = _session_table(c, table_id)
        return session, {r[0].lower() for r in c.execute(
            "SELECT convive FROM badges_table WHERE table_id=? AND session_id=?", (table_id, session))}


def oublier_profil_badge(profil_id: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM badges_table WHERE profil_id=?", (profil_id,))


def fid_annuler_inscription(client_id: str) -> None:
    """Code non envoyé : on ne garde pas un client qui n'a jamais été vérifié."""
    with _conn() as c:
        c.execute("DELETE FROM clients_fidelite WHERE id=? AND verifie_le IS NULL", (client_id,))


def fid_verifier_code(restaurant_id: str, canal: str, identifiant: str, code: str,
                      secret: bytes) -> str | None:
    """client_id si le code est bon (usage unique, 10 min, 5 essais), sinon None."""
    with _conn() as c:
        r = c.execute("SELECT * FROM clients_fidelite WHERE restaurant_id=? AND canal=? AND identifiant=?",
                      (restaurant_id, canal, identifiant)).fetchone()
        if not r or not r["code_hash"] or r["code_essais"] >= fd.CODE_ESSAIS_MAX:
            return None
        if r["code_expire_le"] < datetime.now(timezone.utc).isoformat():
            return None
        c.execute("UPDATE clients_fidelite SET code_essais=code_essais+1 WHERE id=?", (r["id"],))
        if not __import__("hmac").compare_digest(r["code_hash"], fd.hacher_code(code.strip(), secret, r["id"])):
            return None
        c.execute("UPDATE clients_fidelite SET code_hash=NULL, verifie_le=COALESCE(verifie_le, ?) WHERE id=?",
                  (_maintenant(), r["id"]))
        return r["id"]


def fid_client(restaurant_id: str, client_id: str, complet: bool = False) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM clients_fidelite WHERE id=? AND restaurant_id=? AND verifie_le IS NOT NULL",
                      (client_id, restaurant_id)).fetchone()
    return _client_dict(r, complet) if r else None


def fid_historique(client_id: str, limite: int = 20) -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT type, points, cree_le FROM fidelite_mouvements WHERE client_id=? ORDER BY cree_le DESC LIMIT ?",
            (client_id, limite)).fetchall()]


def fid_crediter(restaurant_id: str, client_id: str, ref: str, points: int) -> int:
    """Crédite UNE fois (ref unique). Renvoie les points ajoutés (0 si déjà crédité / rien)."""
    if points <= 0:
        return 0
    with _conn() as c:
        try:
            c.execute("INSERT INTO fidelite_mouvements (id, restaurant_id, client_id, ref, type, points, "
                      "cree_le) VALUES (?,?,?,?,?,?,?)",
                      (_id(), restaurant_id, client_id, ref, "gain", points, _maintenant()))
        except sqlite3.IntegrityError:
            return 0
        c.execute("UPDATE clients_fidelite SET points=points+?, visites=visites+1 WHERE id=?",
                  (points, client_id))
    return points


def fid_paiements_creditables(restaurant_id: str, table_id: str, convive: str, depuis_iso: str) -> list[dict]:
    """Paiements de table réglés par CARTE (rail, donc confirmés), hors pourboire, récents."""
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, montant_cents FROM paiements WHERE restaurant_id=? AND table_id=? AND convive=? "
            "AND moyen='rail' AND regle_le>=?", (restaurant_id, table_id, convive, depuis_iso)).fetchall()]


def fid_vente_creditable(restaurant_id: str, code_suivi: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT id, sous_total_cents FROM ventes WHERE restaurant_id=? AND code_suivi=? "
                      "AND moyen='rail' AND paye_le IS NOT NULL AND statut!='annulee'",
                      (restaurant_id, code_suivi)).fetchone()
    return dict(r) if r else None


def fid_clients(compte_id: str, restaurant_id: str) -> list[dict] | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        return [_client_dict(r) for r in c.execute(
            "SELECT * FROM clients_fidelite WHERE restaurant_id=? AND verifie_le IS NOT NULL "
            "ORDER BY points DESC, nom", (restaurant_id,)).fetchall()]


def fid_utiliser_recompense(compte_id: str, restaurant_id: str, client_id: str) -> dict | None:
    """Le restaurateur remet la récompense : retire `seuil` points, atomiquement. None si impossible."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        cfg = _cfg_fid(c.execute("SELECT fidelite_cfg FROM restaurants WHERE id=?", (restaurant_id,)).fetchone())
        if not cfg["recompense"]:
            return None
        cur = c.execute("UPDATE clients_fidelite SET points=points-? WHERE id=? AND restaurant_id=? "
                        "AND verifie_le IS NOT NULL AND points>=?",
                        (cfg["seuil_recompense"], client_id, restaurant_id, cfg["seuil_recompense"]))
        if cur.rowcount != 1:
            return None
        c.execute("INSERT INTO fidelite_mouvements (id, restaurant_id, client_id, ref, type, points, cree_le) "
                  "VALUES (?,?,?,?,?,?,?)", (_id(), restaurant_id, client_id, "recomp:" + _id(),
                                             "recompense", -cfg["seuil_recompense"], _maintenant()))
    return {"recompense": cfg["recompense"], "points_retires": cfg["seuil_recompense"]}


def fid_effacer(restaurant_id: str, client_id: str, compte_id: str | None = None) -> bool:
    """Effacement RGPD : le client disparaît ; ses mouvements perdent leur lien (refs conservées)."""
    with _conn() as c:
        if compte_id is not None and not _possede(c, compte_id, restaurant_id):
            return False
        c.execute("UPDATE fidelite_mouvements SET client_id=NULL WHERE client_id=?", (client_id,))
        return c.execute("DELETE FROM clients_fidelite WHERE id=? AND restaurant_id=?",
                         (client_id, restaurant_id)).rowcount == 1


# ── S281 — intégration caisse ────────────────────────────────────
def caisse_creer_cle(compte_id: str, restaurant_id: str, nom: str) -> dict | None:
    """Crée une clé API (montrée UNE fois). Seule son empreinte SHA-256 est conservée."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        cle, ident, emp = cs.nouvelle_cle()
        c.execute("INSERT INTO caisse_cles (id, restaurant_id, nom, empreinte, cree_le) VALUES (?,?,?,?,?)",
                  (ident, restaurant_id, (nom or "Caisse").strip()[:60] or "Caisse", emp, _maintenant()))
    return {"id": ident, "cle": cle, "nom": (nom or "Caisse").strip()[:60] or "Caisse"}


def caisse_lister_cles(compte_id: str, restaurant_id: str) -> list[dict] | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        return [dict(r) for r in c.execute(
            "SELECT id, nom, cree_le, revoquee_le, derniere_utilisation FROM caisse_cles "
            "WHERE restaurant_id=? ORDER BY cree_le DESC", (restaurant_id,)).fetchall()]


def caisse_revoquer_cle(compte_id: str, restaurant_id: str, cle_id: str) -> bool:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return False
        return c.execute("UPDATE caisse_cles SET revoquee_le=? WHERE id=? AND restaurant_id=? "
                         "AND revoquee_le IS NULL", (_maintenant(), cle_id, restaurant_id)).rowcount == 1


def caisse_authentifier(cle: str) -> dict | None:
    """{restaurant_id, cle_id} si la clé est authentique et non révoquée, sinon None."""
    ident = cs.identifiant_de(cle)
    if not ident:
        return None
    with _conn() as c:
        r = c.execute("SELECT restaurant_id, empreinte, revoquee_le FROM caisse_cles WHERE id=?", (ident,)).fetchone()
        if not r or r["revoquee_le"] or not cs.cle_valide(cle, r["empreinte"]):
            return None
        c.execute("UPDATE caisse_cles SET derniere_utilisation=? WHERE id=?", (_maintenant(), ident))
    return {"restaurant_id": r["restaurant_id"], "cle_id": ident}


def caisse_journaliser(restaurant_id: str, cle_id: str | None, methode: str, chemin: str, http: int,
                       ref: str = "", detail: str = "") -> None:
    with _conn() as c:
        c.execute("INSERT INTO caisse_journal (id, restaurant_id, cle_id, methode, chemin, http, ref, detail, "
                  "cree_le) VALUES (?,?,?,?,?,?,?,?,?)",
                  (_id(), restaurant_id, cle_id, methode, chemin[:120], http, ref[:80], detail[:200], _maintenant()))
        # Rétention bornée : on garde les 500 derniers appels par restaurant.
        c.execute("DELETE FROM caisse_journal WHERE restaurant_id=? AND id NOT IN (SELECT id FROM "
                  "caisse_journal WHERE restaurant_id=? ORDER BY cree_le DESC LIMIT 500)", (restaurant_id, restaurant_id))


def caisse_lire_journal(compte_id: str, restaurant_id: str, limite: int = 50) -> list[dict] | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        return [dict(r) for r in c.execute(
            "SELECT cle_id, methode, chemin, http, ref, detail, cree_le FROM caisse_journal WHERE restaurant_id=? "
            "ORDER BY cree_le DESC LIMIT ?", (restaurant_id, max(1, min(limite, 200)))).fetchall()]


def _addition_dict(r) -> dict:
    return {"id": r["id"], "ref": r["ref"], "statut": r["statut"], "total_cents": r["total_cents"],
            "convive": r["convive"], "cree_le": r["cree_le"], "paye_le": r["paye_le"]}


def _paye_table(c, table_id: str, session_id: int) -> int:
    return c.execute("SELECT COALESCE(SUM(montant_cents),0) FROM paiements WHERE table_id=? AND session_id=?",
                     (table_id, session_id)).fetchone()[0]


def caisse_pousser(restaurant_id: str, add: dict) -> tuple[str, dict]:
    """Crée / rejoue / met à jour l'addition poussée par la caisse, dans UNE transaction verrouillée.
    Renvoie (code, addition) avec code ∈ cree | identique | mise_a_jour | table_inconnue | conflit.
    Rejeu identique → aucun doublon. Modifiée tant que RIEN n'est payé ; après, refus (conflit)."""
    emp = cs.empreinte_contenu(add)
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        t = c.execute("SELECT id, session_courante FROM tables WHERE restaurant_id=? AND numero=?",
                      (restaurant_id, add["table"])).fetchone()
        if not t:
            c.execute("ROLLBACK")
            return "table_inconnue", {}
        ex = c.execute("SELECT * FROM caisse_additions WHERE restaurant_id=? AND ref=?",
                       (restaurant_id, add["ref"])).fetchone()
        if ex:
            if ex["empreinte"] == emp and ex["statut"] in ("ouverte", "payee"):
                c.execute("ROLLBACK")
                return "identique", _addition_dict(ex)
            if ex["statut"] != "ouverte" or ex["session_id"] != t["session_courante"] \
                    or _paye_table(c, ex["table_id"], ex["session_id"]) > 0:
                c.execute("ROLLBACK")
                return "conflit", _addition_dict(ex)
            # Modification légitime (rien payé) : on REMPLACE les lignes, sans toucher à la cuisine.
            c.execute("DELETE FROM lignes WHERE commande_id=?", (ex["commande_id"],))
            for l in add["lignes"]:
                c.execute("INSERT INTO lignes (id, commande_id, plat_id, nom_plat, prix_cents, quantite, notes) "
                          "VALUES (?,?,?,?,?,?,?)", (_id(), ex["commande_id"], None, l["nom"], l["prix_cents"],
                                                     l["quantite"], ""))
            c.execute("UPDATE caisse_additions SET empreinte=?, total_cents=?, maj_le=?, table_id=? WHERE id=?",
                      (emp, add["total_cents"], _maintenant(), t["id"], ex["id"]))
            c.execute("COMMIT")
            return "mise_a_jour", {**_addition_dict(ex), "total_cents": add["total_cents"]}
        cmd_id, aid = _id(), _id()
        # Commande « servie » : elle compte dans l'addition (QR, paiement carte, partage, TVA) mais
        # n'apparaît JAMAIS en cuisine/bar (qui ne lisent que « en_cuisine »).
        c.execute("INSERT INTO commandes (id, restaurant_id, table_id, session_id, convive, statut, cree_le, "
                  "station) VALUES (?,?,?,?,?,?,?,?)",
                  (cmd_id, restaurant_id, t["id"], t["session_courante"], add["convive"], "servie",
                   _maintenant(), "cuisine"))
        for l in add["lignes"]:
            c.execute("INSERT INTO lignes (id, commande_id, plat_id, nom_plat, prix_cents, quantite, notes) "
                      "VALUES (?,?,?,?,?,?,?)", (_id(), cmd_id, None, l["nom"], l["prix_cents"], l["quantite"], ""))
        c.execute("INSERT INTO caisse_additions (id, restaurant_id, ref, table_id, session_id, commande_id, "
                  "convive, empreinte, total_cents, statut, cree_le, maj_le) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, restaurant_id, add["ref"], t["id"], t["session_courante"], cmd_id, add["convive"], emp,
                   add["total_cents"], "ouverte", _maintenant(), _maintenant()))
        c.execute("COMMIT")
    except Exception:
        try:
            c.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        c.close()
    return "cree", {"id": aid, "ref": add["ref"], "statut": "ouverte", "total_cents": add["total_cents"],
                    "convive": add["convive"]}


def caisse_lire(restaurant_id: str, ref: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM caisse_additions WHERE restaurant_id=? AND ref=?", (restaurant_id, ref)).fetchone()
        if not r:
            return None
        d = _addition_dict(r)
        d["paye_cents"] = _paye_table(c, r["table_id"], r["session_id"])
        d["table"] = (c.execute("SELECT numero FROM tables WHERE id=?", (r["table_id"],)).fetchone() or {"numero": ""})["numero"]
    return d


def caisse_annuler(restaurant_id: str, ref: str) -> str:
    """'annulee' | 'inconnue' | 'conflit' (déjà payée/partiellement payée/clôturée)."""
    c = _conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT * FROM caisse_additions WHERE restaurant_id=? AND ref=?", (restaurant_id, ref)).fetchone()
        if not r:
            c.execute("ROLLBACK")
            return "inconnue"
        if r["statut"] == "annulee":
            c.execute("ROLLBACK")
            return "annulee"                                   # idempotent
        if r["statut"] != "ouverte" or _paye_table(c, r["table_id"], r["session_id"]) > 0:
            c.execute("ROLLBACK")
            return "conflit"
        c.execute("DELETE FROM lignes WHERE commande_id=?", (r["commande_id"],))
        c.execute("DELETE FROM commandes WHERE id=?", (r["commande_id"],))
        c.execute("UPDATE caisse_additions SET statut='annulee', maj_le=? WHERE id=?", (_maintenant(), r["id"]))
        c.execute("COMMIT")
        return "annulee"
    except Exception:
        try:
            c.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        c.close()


def _caisse_evenement(c, restaurant_id: str, type_: str, data: dict) -> None:
    """Met l'événement en boîte d'envoi — seulement si un webhook est configuré."""
    if not c.execute("SELECT 1 FROM caisse_config WHERE restaurant_id=? AND webhook_url IS NOT NULL AND webhook_url!=''",
                     (restaurant_id,)).fetchone():
        return
    eid = _id()
    c.execute("INSERT INTO caisse_evenements (id, restaurant_id, type, corps, statut, prochain_essai, cree_le) "
              "VALUES (?,?,?,?,?,?,?)",
              (eid, restaurant_id, type_, json.dumps({"id": eid, "type": type_, "cree_le": _maintenant(),
                                                      "data": data}, ensure_ascii=False, separators=(",", ":")),
               "attente", _maintenant(), _maintenant()))


def _caisse_apres_paiement(c, restaurant_id: str, table_id: str, session_id: int) -> None:
    """Appelé DANS la transaction du paiement : si la table est soldée, les additions de caisse
    ouvertes passent « payée » et l'événement part en boîte d'envoi (même transaction : jamais
    « payé » sans événement, ni l'inverse)."""
    ouvertes = c.execute("SELECT * FROM caisse_additions WHERE table_id=? AND session_id=? AND statut='ouverte'",
                         (table_id, session_id)).fetchall()
    if not ouvertes:
        return
    total = c.execute("SELECT COALESCE(SUM(l.prix_cents*l.quantite),0) FROM lignes l JOIN commandes m "
                      "ON m.id=l.commande_id WHERE m.table_id=? AND m.session_id=?", (table_id, session_id)).fetchone()[0]
    paye = _paye_table(c, table_id, session_id)
    if paye < total:
        return
    pourb = c.execute("SELECT COALESCE(SUM(pourboire_cents),0) FROM paiements WHERE table_id=? AND session_id=?",
                      (table_id, session_id)).fetchone()[0]
    moyens = sorted({r["moyen"] for r in c.execute(
        "SELECT moyen FROM paiements WHERE table_id=? AND session_id=?", (table_id, session_id)).fetchall()})
    numero = (c.execute("SELECT numero FROM tables WHERE id=?", (table_id,)).fetchone() or {"numero": ""})["numero"]
    for a in ouvertes:
        c.execute("UPDATE caisse_additions SET statut='payee', paye_le=?, maj_le=? WHERE id=?",
                  (_maintenant(), _maintenant(), a["id"]))
        _caisse_evenement(c, restaurant_id, "addition.payee",
                          {"ref": a["ref"], "table": numero, "total_cents": a["total_cents"],
                           "paye_cents": paye, "pourboire_cents": pourb, "moyens": moyens})


def _caisse_cloture(c, restaurant_id: str, table_id: str, session_id: int) -> None:
    """Clôture de table avec une addition de caisse encore ouverte (départ sans payer) : on le dit."""
    for a in c.execute("SELECT * FROM caisse_additions WHERE table_id=? AND session_id=? AND statut='ouverte'",
                       (table_id, session_id)).fetchall():
        c.execute("UPDATE caisse_additions SET statut='cloturee', maj_le=? WHERE id=?", (_maintenant(), a["id"]))
        _caisse_evenement(c, restaurant_id, "addition.cloturee",
                          {"ref": a["ref"], "total_cents": a["total_cents"],
                           "paye_cents": _paye_table(c, table_id, session_id)})


def caisse_config(compte_id: str, restaurant_id: str) -> dict | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT webhook_url, webhook_secret FROM caisse_config WHERE restaurant_id=?", (restaurant_id,)).fetchone()
    return {"webhook_url": (r["webhook_url"] if r else "") or "", "webhook_secret": (r["webhook_secret"] if r else "") or ""}


def caisse_enregistrer_webhook(compte_id: str, restaurant_id: str, url: str, regenerer: bool = False) -> dict | None:
    """Pose l'URL du webhook (vide = désactive). Le secret de signature est créé au premier réglage."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        r = c.execute("SELECT webhook_secret FROM caisse_config WHERE restaurant_id=?", (restaurant_id,)).fetchone()
        secret = (r["webhook_secret"] if r and r["webhook_secret"] and not regenerer else None) or cs.nouveau_secret_webhook()
        c.execute("INSERT INTO caisse_config (restaurant_id, webhook_url, webhook_secret) VALUES (?,?,?) "
                  "ON CONFLICT(restaurant_id) DO UPDATE SET webhook_url=excluded.webhook_url, "
                  "webhook_secret=excluded.webhook_secret", (restaurant_id, url, secret))
    return {"webhook_url": url, "webhook_secret": secret}


def caisse_evenements_dus(maintenant_iso: str, limite: int = 20) -> list[dict]:
    with _conn() as c:
        return [dict(r) | {"config": dict(c.execute("SELECT webhook_url, webhook_secret FROM caisse_config "
                                                     "WHERE restaurant_id=?", (r["restaurant_id"],)).fetchone() or {})}
                for r in c.execute("SELECT * FROM caisse_evenements WHERE statut='attente' AND prochain_essai<=? "
                                   "ORDER BY cree_le LIMIT ?", (maintenant_iso, limite)).fetchall()]


def caisse_resultat_envoi(evenement_id: str, ok: bool, erreur: str = "") -> None:
    """Livré, ou reprogrammé avec un délai croissant (1 min → 12 h), puis abandonné et visible."""
    with _conn() as c:
        r = c.execute("SELECT tentatives FROM caisse_evenements WHERE id=?", (evenement_id,)).fetchone()
        if not r:
            return
        n = r["tentatives"] + 1
        if ok:
            c.execute("UPDATE caisse_evenements SET statut='livre', tentatives=?, livre_le=?, derniere_erreur=NULL "
                      "WHERE id=?", (n, _maintenant(), evenement_id))
        elif n > len(cs.BACKOFF_S):
            c.execute("UPDATE caisse_evenements SET statut='echoue', tentatives=?, derniere_erreur=? WHERE id=?",
                      (n, erreur[:200], evenement_id))
        else:
            suivant = (datetime.now(timezone.utc) + timedelta(seconds=cs.BACKOFF_S[n - 1])).isoformat()
            c.execute("UPDATE caisse_evenements SET tentatives=?, prochain_essai=?, derniere_erreur=? WHERE id=?",
                      (n, suivant, erreur[:200], evenement_id))


def caisse_lister_evenements(compte_id: str, restaurant_id: str, limite: int = 30) -> list[dict] | None:
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return None
        return [dict(r) for r in c.execute(
            "SELECT id, type, statut, tentatives, livre_le, derniere_erreur, cree_le FROM caisse_evenements "
            "WHERE restaurant_id=? ORDER BY cree_le DESC LIMIT ?", (restaurant_id, limite)).fetchall()]


def table_code_par_numero(restaurant_id: str, numero: str) -> str | None:
    with _conn() as c:
        r = c.execute("SELECT code FROM tables WHERE restaurant_id=? AND numero=?", (restaurant_id, numero)).fetchone()
    return r["code"] if r else None


def caisse_ping(compte_id: str, restaurant_id: str) -> bool:
    """Met un événement de TEST en boîte d'envoi (la caisse vérifie sa réception et sa signature)."""
    with _conn() as c:
        if not _possede(c, compte_id, restaurant_id):
            return False
        n0 = c.execute("SELECT COUNT(*) FROM caisse_evenements WHERE restaurant_id=?", (restaurant_id,)).fetchone()[0]
        _caisse_evenement(c, restaurant_id, "ping", {"message": "Webhook de test"})
        return c.execute("SELECT COUNT(*) FROM caisse_evenements WHERE restaurant_id=?", (restaurant_id,)).fetchone()[0] > n0
