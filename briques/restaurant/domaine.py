"""Sous-domaine CŒUR du service à table (DDD pragmatique, dans la brique).

Ce module est **PUR** : aucune I/O, aucune dépendance à SQLite ou FastAPI. Il porte le
langage ubiquitaire (Argent, Convive, …) et les invariants de calcul, testables en
microsecondes. Les repositories (`stockage.py`) et la couche interface (`main.py`)
s'appuient dessus. On introduit les agrégats/objets-valeur AU FIL DE L'EAU (S81→S83) :
ici on pose l'objet-valeur `Argent`, l'entité `Convive` et le groupage d'une commande
multi-convive (« pour qui » par ligne).
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass

# Longueur du code partagé d'une tablée (PIN à 4 chiffres, façon code Wi-Fi : court à
# dicter à voisin de table, jetable — il ne protège qu'une addition en cours).
LONGUEUR_PIN = 4


# ── Objet-valeur : Argent ────────────────────────────────────────
@dataclass(frozen=True)
class Argent:
    """Montant monétaire en CENTIMES + devise. Immuable (objet-valeur).

    On reste en entiers (centimes) pour éviter les flottants : un euro = 100. Les
    opérations exigent la même devise (on ne mélange pas EUR et USD par accident)."""

    cents: int
    devise: str = "EUR"

    def __post_init__(self) -> None:
        # Normalise : centimes entiers, devise en majuscules.
        object.__setattr__(self, "cents", int(self.cents))
        object.__setattr__(self, "devise", (self.devise or "EUR").upper())

    @classmethod
    def zero(cls, devise: str = "EUR") -> "Argent":
        return cls(0, devise)

    def _meme_devise(self, autre: "Argent") -> None:
        if self.devise != autre.devise:
            raise ValueError(f"Devises incompatibles : {self.devise} ≠ {autre.devise}")

    def plus(self, autre: "Argent") -> "Argent":
        self._meme_devise(autre)
        return Argent(self.cents + autre.cents, self.devise)

    def fois(self, n: int) -> "Argent":
        return Argent(self.cents * int(n), self.devise)

    def borne_positif(self) -> "Argent":
        """Jamais négatif (ex. un « reste à payer » ne descend pas sous 0)."""
        return self if self.cents >= 0 else Argent.zero(self.devise)

    def __add__(self, autre: "Argent") -> "Argent":
        return self.plus(autre)


# ── Entité : Convive ─────────────────────────────────────────────
@dataclass(frozen=True)
class Convive:
    """Une personne attablée. Identifiée par son nom (prénom ou place « A/B/C »).

    Le nom est l'identité dans une session : c'est lui qui porte la part d'addition.
    Vide → « Convive » (jamais d'attribution anonyme cassée)."""

    nom: str

    @classmethod
    def normaliser(cls, brut: str | None, defaut: str = "Convive") -> str:
        """Nettoie un nom de convive. Source unique de la règle (back + front s'alignent)."""
        # Ni apostrophe droite ni antislash : le nom est recopié dans des attributs de page.
        return (brut or "").replace("'", "’").replace("\\", "").strip() or defaut


# ── Agrégat racine : SessionDeTable ──────────────────────────────
@dataclass(frozen=True)
class SessionDeTable:
    """La tablée qui partage UNE addition à un instant donné (agrégat racine du service
    à table). Identité = (table, numéro de session) ; `numero` = compteur incrémenté à
    chaque clôture → une nouvelle tablée = une nouvelle session, l'ancienne est archivée
    en ticket. Plusieurs appareils peuvent partager la même session.

    `code_pin` (optionnel) protège l'addition en cours : tant qu'il est posé, un appareil
    doit le présenter pour REJOINDRE la table (commander / régler / voir l'addition).
    `None` = table OUVERTE (défaut historique : tout scan du QR rejoint directement, aucun
    code) — on ne casse pas l'existant, le PIN est un réglage opt-in du restaurateur."""

    table_id: str
    numero: int
    code_pin: str | None = None

    @property
    def demarree(self) -> bool:
        """Vrai si un 1er appareil a DÉMARRÉ la session (un PIN protège déjà l'addition)."""
        return bool(self.code_pin)

    def autorise(self, pin_saisi: str | None) -> bool:
        """Un appareil peut rejoindre si la session n'exige aucun code (table ouverte) OU si
        le PIN saisi correspond. Comparaison à temps constant (anti-timing). Fail-closed :
        un PIN attendu mais vide/incorrect → refus."""
        if not self.code_pin:
            return True
        return hmac.compare_digest(str(pin_saisi or ""), str(self.code_pin))


# ── Service de domaine : répartition flexible de l'addition (S83) ─
def parts_egales(total_cents: int, parts: int) -> list[int]:
    """Partage `total_cents` en `parts` PARTS ÉGALES, en centimes, somme EXACTE.

    Le résidu (centimes non divisibles) est étalé sur les PREMIÈRES parts → personne
    ne paie un centime de plus que nécessaire et le total tombe juste (jamais 3×3,33 €
    pour 10 € qui laisserait 1 centime orphelin). Ex. 1000/3 → [334, 333, 333].
    Pur, sans I/O. `parts` ≥ 1 (sinon 1 part = le tout) ; total négatif borné à 0."""
    parts = max(1, int(parts))
    total = max(0, int(total_cents))
    base, residu = divmod(total, parts)
    return [base + (1 if i < residu else 0) for i in range(parts)]


def montant_a_encaisser(reste_global_cents: int, mode: str, *, du_convive_cents: int = 0,
                        total_cents: int = 0, parts: int = 0, montant_cents: int = 0) -> int:
    """Calcule, côté SERVEUR, le montant réellement encaissable pour un paiement, selon le
    `mode` de répartition, TOUJOURS borné au reste GLOBAL de la table (anti-surpaiement :
    on n'encaisse jamais plus que ce qui reste dû à la table, peu importe le mode).

    - `part`    : la part propre du convive (« chacun ses plats », défaut historique).
    - `egal`    : une part d'un partage égal du TOTAL en `parts` (la plus grosse part ;
                  le dernier payeur règle le reliquat, plus petit → somme exacte).
    - `libre`   : un montant arbitraire choisi par le payeur (« je mets 30 € »).
    - `tournee` : TOUT le reste de la table d'un coup (« je paye ma tournée » : un convive
                  régale toute la tablée). Égal au reste global, donc solde la table.

    Retourne le montant borné (≥ 0). 0 → rien à encaisser (déjà soldé / saisie vide)."""
    reste = max(0, int(reste_global_cents))
    if reste <= 0:
        return 0
    if mode == "egal":
        vise = parts_egales(total_cents, parts)[0] if parts else 0
    elif mode == "libre":
        vise = max(0, int(montant_cents))
    elif mode == "tournee":           # « je paye ma tournée » : tout le reste de la table
        vise = reste
    else:  # "part" (défaut) — le reste dû propre au convive
        vise = max(0, int(du_convive_cents))
    return min(vise, reste)


# ── Objet-valeur : Note d'avis (1 à 5 étoiles) ───────────────────
NOTE_MIN, NOTE_MAX = 1, 5


def normaliser_note(brut) -> int | None:
    """Valide une note d'avis : un entier **borné à 1–5 étoiles**. Source unique de la règle
    (back + front s'alignent). Retourne None si la saisie n'est pas convertible (≠ « note 0 »
    silencieuse) → l'appelant refuse explicitement. Un float (4.0) est accepté et tronqué."""
    try:
        n = int(brut)
    except (TypeError, ValueError):
        return None
    if n < NOTE_MIN or n > NOTE_MAX:
        return None
    return n


def moyenne_notes(notes: list[int] | None) -> float:
    """Moyenne d'une liste de notes, arrondie à **une décimale** (ex. 4.3). Liste vide → 0.0
    (pas de division par zéro, et « aucun avis » se lit comme 0). Pur, sans I/O."""
    notes = [n for n in (notes or []) if n is not None]
    if not notes:
        return 0.0
    return round(sum(notes) / len(notes), 1)


# ── Service de domaine : groupage d'une commande multi-convive ───
def grouper_par_convive(plats: list | None, convive_defaut: str = "") -> list[tuple[str, list]]:
    """Range les lignes d'un panier PAR convive, en conservant l'ordre d'apparition.

    Chaque item peut porter son propre `convive` (« pour qui » choisi à l'ajout) ; sinon
    on retombe sur `convive_defaut`. Retourne [(convive, [items]), …] → le repository créera
    UNE commande par convive (la cuisine reste groupée par personne). Pur, sans I/O."""
    groupes: dict[str, list] = {}
    ordre: list[str] = []
    for item in plats or []:
        conv = Convive.normaliser(item.get("convive"), Convive.normaliser(convive_defaut))
        if conv not in groupes:
            groupes[conv] = []
            ordre.append(conv)
        groupes[conv].append(item)
    return [(conv, groupes[conv]) for conv in ordre]


# ── Stations (cuisine / bar) et services (entrée / plat / dessert) — S267 ────────────
STATIONS = ("cuisine", "bar")
SERVICES = ("entree", "plat", "dessert")


def _sans_accent(s: str) -> str:
    import unicodedata
    return "".join(ch for ch in unicodedata.normalize("NFD", (s or "").lower())
                   if unicodedata.category(ch) != "Mn")


_MOTS_BAR = ("boisson", "bar", "vin", "biere", "cocktail", "soft", "alcool", "spiritueux",
             "digestif", "aperitif", "cafe", "the ", "jus", "eau", "champagne", "whisky")
_MOTS_ENTREE = ("entree", "starter", "apero", "tapas", "salade")
_MOTS_DESSERT = ("dessert", "sucre", "glace", "patisserie", "gourmandise")


def deduire_station(categorie: str) -> str:
    """Station par défaut d'un plat d'après sa catégorie de carte (Boissons → bar)."""
    c = _sans_accent(categorie) + " "
    return "bar" if any(m in c for m in _MOTS_BAR) else "cuisine"


def deduire_service(categorie: str) -> str:
    """Service par défaut (entrée / plat / dessert) d'après la catégorie ; défaut = plat."""
    c = _sans_accent(categorie)
    if any(m in c for m in _MOTS_DESSERT):
        return "dessert"
    if any(m in c for m in _MOTS_ENTREE):
        return "entree"
    return "plat"


def normaliser_station(brut, categorie: str = "") -> str:
    """Station valide, sinon déduite de la catégorie (jamais d'erreur : défaut sûr)."""
    v = str(brut or "").strip().lower()
    return v if v in STATIONS else deduire_station(categorie)


def normaliser_service(brut, categorie: str = "") -> str:
    v = str(brut or "").strip().lower().replace("é", "e")
    return v if v in SERVICES else deduire_service(categorie)


# ── Rôles d'équipe (S268) ─────────────────────────────────────────────────────────
# Le PATRON est le compte restaurateur (tout). L'ÉQUIPE se connecte avec nom + code et n'a
# accès qu'à une liste BLANCHE d'actions : tout ce qui n'y figure pas est refusé (fail-closed).
import re as _re

ROLES_EQUIPE = ("cuisinier", "barman", "serveur")

_LECTURE_BASE = [("GET", r""), ("GET", r"/plats")]
_STATUT = [("POST", r"/commandes/[^/]+/statut")]
# S284 : l'équipe SAISIT (relevés, nettoyages, lots) ; le patron règle et exporte.
_HYGIENE_EQUIPE = [("GET", r"/hygiene/aujourdhui"), ("POST", r"/hygiene/releves"), ("POST", r"/hygiene/nettoyages"),
                   ("GET", r"/hygiene/lots"), ("POST", r"/hygiene/lots"), ("POST", r"/hygiene/lots/lire-etiquette"),
                   ("POST", r"/hygiene/lots/[^/]+/ouvrir"), ("POST", r"/hygiene/lots/[^/]+/cloturer")]
_PERMISSIONS: dict[str, list[tuple[str, str]]] = {
    "cuisinier": _LECTURE_BASE + _STATUT + _HYGIENE_EQUIPE + [("GET", r"/cuisine"), ("PATCH", r"/plats/[^/]+")],
    "barman": _LECTURE_BASE + _STATUT + _HYGIENE_EQUIPE + [("GET", r"/cuisine"), ("PATCH", r"/plats/[^/]+")],
    "serveur": _LECTURE_BASE + _STATUT + _HYGIENE_EQUIPE + [
        ("GET", r"/cuisine"), ("GET", r"/salle"), ("POST", r"/tables/[^/]+/appel/acquitter"), ("GET", r"/tables"), ("GET", r"/tables/[^/]+/addition"),
        ("POST", r"/tables/[^/]+/paiement-especes"), ("POST", r"/tables/[^/]+/cloturer"),
        ("DELETE", r"/commandes/[^/]+"),
        ("GET", r"/ventes"), ("POST", r"/ventes/[^/]+/statut"),
        ("GET", r"/soirees"), ("GET", r"/soirees/[^/]+"),                    # S292 : animer
        ("POST", r"/soirees/[^/]+/(lancer|suivante|reveler|terminer)")],
}
# Champs de plat qu'un membre d'équipe peut changer (portions du jour, rupture) — jamais prix/carte.
CHAMPS_PLAT_EQUIPE = ("stock", "disponible")
# Station imposée à un rôle (None = toutes) : le cuisinier ne voit que la cuisine, le barman que le bar.
STATION_DU_ROLE = {"cuisinier": "cuisine", "barman": "bar"}


def role_autorise(role: str, methode: str, sous_chemin: str) -> bool:
    """Vrai si `role` peut faire `methode` sur `sous_chemin` (relatif à /restaurants/{id})."""
    for m, motif in _PERMISSIONS.get(role, []):
        if m == methode.upper() and _re.fullmatch(motif, sous_chemin.rstrip("/") if sous_chemin != "/" else ""):
            return True
    return False


# ── Plan de salle : statut d'une table (S269) ─────────────────────────────────────
FORMES_TABLE = ("carree", "ronde", "rect", "ovale", "longue", "comptoir")
# Capacité proposée à la création selon la forme (modifiable ensuite, bornée 1–30).
PLACES_PAR_DEFAUT = {"carree": 4, "ronde": 4, "rect": 6, "ovale": 6, "longue": 10, "comptoir": 8}
APPELS = ("serveur", "addition")
STATUTS_TABLE = ("libre", "commande", "en_repas", "a_encaisser", "a_cloturer")


def normaliser_forme(brut) -> str:
    v = str(brut or "").strip().lower()
    return v if v in FORMES_TABLE else "carree"


def borner_pct(brut) -> float | None:
    """Position en % du plan (0–100), ou None si absente/illisible (= table non placée)."""
    try:
        return None if brut is None else round(max(0.0, min(100.0, float(brut))), 2)
    except (TypeError, ValueError):
        return None


def statut_table(nb_commandes: int, nb_en_attente: int, total_cents: int, reste_cents: int,
                 appel: str | None = None) -> str:
    """Statut affiché d'une table pour la session courante. Pur, sans I/O.

    libre        : aucune commande ;
    commande     : au moins une commande pas encore prête/servie (en préparation) ;
    en_repas     : tout est servi/prêt, il reste à payer ;
    a_encaisser  : le client a demandé l'addition et il reste à payer ;
    a_cloturer   : tout est réglé, la table peut être clôturée."""
    if nb_commandes <= 0:
        return "libre"
    if reste_cents <= 0 and total_cents > 0:
        return "a_cloturer"
    if nb_en_attente > 0:
        return "commande"
    return "a_encaisser" if appel == "addition" else "en_repas"


# ── S278 — Transparence des frais ────────────────────────────────
# Frais de traitement carte estimés (Stripe, cartes européennes standard : 1,5 % + 0,25 €).
# Une ESTIMATION, réglable par env ; le relevé Stripe fait foi.
FRAIS_STRIPE_BPS_DEFAUT = 150
FRAIS_STRIPE_FIXE_DEFAUT = 25


def frais_paiement(brut_cents: int, commission_bps: int, stripe_bps: int = FRAIS_STRIPE_BPS_DEFAUT,
                   stripe_fixe_cents: int = FRAIS_STRIPE_FIXE_DEFAUT,
                   stripe_a_charge_restaurant: bool = False) -> dict:
    """Ventile UN encaissement en ligne : commission plateforme (réelle, en points de base) et
    frais de traitement carte (estimés). Pur, en centimes entiers, jamais négatif.

    Par défaut les frais Stripe sont supportés par la PLATEFORME (compte connecté créé avec
    `fees_collector: application`) : ils sont montrés à titre indicatif mais ne réduisent PAS le
    net du restaurateur (`net = brut − commission`). Avec `stripe_a_charge_restaurant`, ils sont
    déduits du net."""
    brut = max(0, int(brut_cents))
    com = brut * max(0, int(commission_bps)) // 10_000
    stripe = (brut * max(0, int(stripe_bps)) // 10_000 + max(0, int(stripe_fixe_cents))) if brut else 0
    com, stripe = min(com, brut), min(stripe, brut - min(com, brut))
    return {"brut_cents": brut, "commission_cents": com, "frais_stripe_cents": stripe,
            "stripe_a_charge_restaurant": bool(stripe_a_charge_restaurant),
            "net_cents": brut - com - (stripe if stripe_a_charge_restaurant else 0)}


def synthese_frais(lignes: list[dict]) -> dict:
    """Totaux d'une liste de lignes déjà ventilées par `frais_paiement`."""
    tot = {k: sum(l[k] for l in lignes) for k in
           ("brut_cents", "commission_cents", "frais_stripe_cents", "net_cents")}
    tot["nb"] = len(lignes)
    # Coût RÉEL pour le restaurateur : la commission, plus les frais carte seulement s'il les supporte.
    tot["frais_total_cents"] = tot["brut_cents"] - tot["net_cents"]
    tot["taux_effectif_pct"] = (round(100 * tot["frais_total_cents"] / tot["brut_cents"], 2)
                                if tot["brut_cents"] else 0.0)
    return tot


def csv_frais(lignes: list[dict]) -> str:  # colonne frais_stripe_estimes = indicatif sauf si à charge
    """CSV du mois pour le tableur / l'expert-comptable (séparateur « ; », décimale « , »)."""
    def e(c: int) -> str:
        return f"{c / 100:.2f}".replace(".", ",")
    sortie = ["date;origine;reference;encaisse;commission_plateforme;frais_stripe_estimes;net_estime"]
    for l in lignes:
        sortie.append(";".join([l["date"], l["origine"], str(l["reference"]), e(l["brut_cents"]),
                                e(l["commission_cents"]), e(l["frais_stripe_cents"]),
                                e(l["net_cents"])]))
    t = synthese_frais(lignes)
    sortie.append(";".join(["TOTAL", "", "", e(t["brut_cents"]), e(t["commission_cents"]),
                            e(t["frais_stripe_cents"]), e(t["net_cents"])]))
    return "\r\n".join(sortie) + "\r\n"
