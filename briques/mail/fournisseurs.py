"""Fournisseurs de boîte mail — interface PROVIDER-AGNOSTIQUE.

Deux fournisseurs, choisis selon qu'un compte IMAP est configuré pour le tenant :

  • `Mock` : par défaut, **honnête**. Aucune connexion réseau, une petite boîte SIMULÉE
             seedée (factures, rdv, perso, newsletter…) pour la démo et les tests. Tous les
             messages portent `source="simule"` : jamais un faux mail présenté comme réel.
  • `Imap` : réel via `imaplib` (stdlib) en **TLS**. La LECTURE ouvre la boîte en
             `readonly=True` (lire ne pose JAMAIS \\Seen). Les ACTIONS d'écriture explicites —
             marquer lu/non lu, déplacer, supprimer (→ corbeille) — ouvrent la boîte en
             lecture-écriture et opèrent par **UID** (STORE/MOVE/COPY), l'identifiant stable d'un
             message (insensible aux décalages de numéros de séquence après suppression).
             Mot de passe d'application (Gmail/Outlook/n'importe quel IMAP). Import paresseux : le
             mock et les tests tournent sans rien installer.

Le mot de passe ne transite jamais en clair dans une réponse, un log ou une erreur.
"""
from __future__ import annotations

import email
import email.utils
import imaplib
import re
from datetime import datetime, timezone
from email.header import decode_header, make_header

# ── Fournisseur MOCK (honnête, boîte simulée seedée) ─────────────────────────
_SEED = [
    {"id": "m1", "de": "compta@hebergeur-cloud.fr", "de_nom": "Hébergeur Cloud",
     "sujet": "Votre facture de juin est disponible",
     "extrait": "Bonjour, votre facture FAC-2026-06 d'un montant de 49,00 € est prête.",
     "corps": "Bonjour,\n\nVotre facture FAC-2026-06 d'un montant de 49,00 € est disponible "
              "dans votre espace client. Le prélèvement interviendra le 5 juillet.\n\nCordialement,\nLe service compta",
     "lu": False, "dossier": "INBOX"},
    {"id": "m2", "de": "marina@example.com", "de_nom": "Marina",
     "sujet": "On se cale pour le déjeuner de jeudi ?",
     "extrait": "Coucou ! Tu es dispo jeudi midi pour un déjeuner rapide vers 12h30 ?",
     "corps": "Coucou !\n\nTu es dispo jeudi midi pour un déjeuner rapide vers 12h30 ? "
              "On pourrait essayer le nouveau resto à côté du bureau.\n\nBisous,\nMarina",
     "lu": False, "dossier": "INBOX"},
    {"id": "m3", "de": "no-reply@reseau-social.com", "de_nom": "RéseauSocial",
     "sujet": "Nouvelle connexion à votre compte",
     "extrait": "Une connexion a été détectée depuis un nouvel appareil. Si ce n'est pas vous…",
     "corps": "Une connexion a été détectée depuis un nouvel appareil (Paris, FR). "
              "Si ce n'est pas vous, sécurisez votre compte.",
     "lu": False, "dossier": "INBOX"},
    {"id": "m4", "de": "newsletter@boutique-deco.fr", "de_nom": "Boutique Déco",
     "sujet": "🔥 Soldes : -50% sur tout le mobilier ce week-end !",
     "extrait": "Profitez de -50% sur une sélection de meubles. Offre valable jusqu'à dimanche.",
     "corps": "Soldes exceptionnels ! -50% sur le mobilier. Cliquez pour en profiter. "
              "Pour vous désabonner, cliquez ici.",
     # Cet exemple porte une vraie partie HTML (style inline + image DISTANTE = pixel/visuel
     # de tracking) pour démontrer le rendu fidèle en iframe sandboxée + le blocage par défaut.
     "corps_html": (
         "<div style=\"font-family:Arial,sans-serif;max-width:560px;margin:auto\">"
         "<h1 style=\"color:#c026d3\">🔥 Soldes -50%</h1>"
         "<p>Profitez de <b>-50%</b> sur une sélection de meubles. "
         "Offre valable <i>jusqu'à dimanche</i>.</p>"
         "<img src=\"https://example.com/banniere-promo.png\" alt=\"Bannière promo\" width=\"560\">"
         "<p><a href=\"https://boutique-deco.fr/soldes\">J'en profite</a> · "
         "<a href=\"https://boutique-deco.fr/desabo\">Se désabonner</a></p></div>"),
     "lu": True, "dossier": "INBOX"},
    {"id": "m5", "de": "thomas.client@entreprise.com", "de_nom": "Thomas (client)",
     "sujet": "URGENT — relance sur le devis signé",
     "extrait": "Bonjour, je n'ai toujours pas reçu le démarrage des travaux promis lundi…",
     "corps": "Bonjour,\n\nJe me permets de vous relancer : nous avions convenu d'un démarrage "
              "lundi et je n'ai aucune nouvelle. C'est urgent pour nous.\n\nMerci de me rappeler.\nThomas",
     "lu": False, "dossier": "INBOX"},
    {"id": "m6", "de": "rdv@cabinet-medical.fr", "de_nom": "Cabinet médical",
     "sujet": "Confirmation de votre rendez-vous du 28 juin",
     "extrait": "Nous vous confirmons votre rendez-vous le 28 juin à 9h15.",
     "corps": "Bonjour, nous vous confirmons votre rendez-vous le 28 juin à 9h15. "
              "Merci d'arriver 5 minutes en avance.",
     "lu": True, "dossier": "INBOX"},
    {"id": "m7", "de": "support@outil-saas.io", "de_nom": "Outil SaaS",
     "sujet": "Votre abonnement sera renouvelé dans 3 jours",
     "extrait": "Votre abonnement Pro (19 €/mois) sera renouvelé automatiquement le 24 juin.",
     "corps": "Votre abonnement Pro (19 €/mois) sera renouvelé automatiquement le 24 juin. "
              "Gérez votre abonnement depuis votre espace.",
     "lu": False, "dossier": "INBOX"},
    {"id": "m8", "de": "papa@example.com", "de_nom": "Papa",
     "sujet": "Photos du week-end",
     "extrait": "Je t'envoie les quelques photos du week-end dernier, on s'est bien amusés !",
     "corps": "Coucou,\n\nJe t'envoie les quelques photos du week-end dernier, on s'est bien "
              "amusés ! Appelle-nous quand tu peux.\n\nPapa",
     "lu": True, "dossier": "INBOX"},
]


class Mock:
    """Boîte SIMULÉE locale. Aucune connexion : sert la démo, les tests et le dev souverain."""

    nom = "mock"

    def recuperer(self, dossier: str = "INBOX", limite: int = 50, adresses=()) -> list[dict]:
        msgs = [dict(m, source="simule") for m in _SEED if m["dossier"] == dossier]
        return msgs[:limite]

    # La boîte simulée n'a pas de serveur : ces actions « réussissent » côté fournisseur ;
    # l'effet réel (lu / retrait / dossier) est porté par le cache local (cf. main.py / stockage).
    def marquer_lu(self, uid: str, lu: bool = True, dossier: str = "INBOX") -> bool:
        return True

    def deplacer(self, uid: str, destination: str, dossier: str = "INBOX") -> bool:
        return True

    def supprimer(self, uid: str, dossier: str = "INBOX") -> bool:
        return True


# ── Fournisseur IMAP réel (lecture seule) ────────────────────────────────────
def _decoder(brut) -> str:
    """Décode un en-tête MIME (sujet/expéditeur encodés) en texte lisible."""
    if not brut:
        return ""
    try:
        return str(make_header(decode_header(brut)))
    except Exception:  # noqa: BLE001 — un en-tête tordu ne doit pas casser la liste
        return str(brut)


def _decoder_partie(part: email.message.Message) -> str:
    """Décode le payload d'une partie MIME dans son charset (repli tolérant)."""
    try:
        return part.get_payload(decode=True).decode(
            part.get_content_charset() or "utf-8", "replace")
    except Exception:  # noqa: BLE001 — une partie tordue ne doit pas casser le message
        return ""


def _destinataires(msg: email.message.Message) -> str:
    """Adresses de To et Cc, en minuscules, séparées par des espaces."""
    bruts = [str(v) for champ in ("To", "Cc") for v in msg.get_all(champ, [])]
    return " ".join(a.lower() for _, a in email.utils.getaddresses(bruts) if a)


def _strip_tags(html: str) -> str:
    """Texte lisible approximatif depuis du HTML (repli d'extrait quand pas de text/plain)."""
    txt = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    txt = (txt.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
              .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
    return re.sub(r"\s+", " ", txt).strip()


def _extrait_corps(msg: email.message.Message, limite: int = 600) -> tuple[str, str, str]:
    """(corps_texte, corps_html, extrait) — garde le text/plain ET le text/html.

    Beaucoup d'emails modernes n'ont QU'une partie HTML : on la conserve pour un rendu
    fidèle (iframe sandboxée côté UI), et on dérive un extrait lisible depuis le HTML
    faute de text/plain. Les pièces jointes sont ignorées."""
    corps, corps_html = "", ""
    if msg.is_multipart():
        for part in msg.walk():
            if "attachment" in str(part.get("Content-Disposition") or ""):
                continue
            ctype = part.get_content_type()
            if ctype == "text/plain" and not corps:
                corps = _decoder_partie(part)
            elif ctype == "text/html" and not corps_html:
                corps_html = _decoder_partie(part)
    else:
        contenu = _decoder_partie(msg)
        if msg.get_content_type() == "text/html":
            corps_html = contenu
        else:
            corps = contenu
    corps = re.sub(r"\n{3,}", "\n\n", corps).strip()
    base = corps or _strip_tags(corps_html)
    extrait = re.sub(r"\s+", " ", base)[:limite].strip()
    return corps, corps_html, extrait


class Imap:
    """Connexion IMAP réelle, **lecture seule**. `compte` = {host, port, utilisateur, mot_de_passe}.

    On ouvre la boîte en `readonly=True` : lire un message ne le marque PAS comme lu côté serveur
    et rien n'est jamais supprimé/déplacé. Le drapeau « lu » renvoyé reflète l'état serveur (\\Seen)."""

    nom = "imap"

    def __init__(self, compte: dict):
        self.host = compte["host"]
        self.port = int(compte.get("port") or 993)
        self.utilisateur = compte["utilisateur"]
        self._mdp = compte["mot_de_passe"]

    def _connecter(self) -> imaplib.IMAP4_SSL:
        m = imaplib.IMAP4_SSL(self.host, self.port)
        m.login(self.utilisateur, self._mdp)
        return m

    def recuperer(self, dossier: str = "INBOX", limite: int = 50, adresses=()) -> list[dict]:
        m = self._connecter()
        try:
            m.select(dossier, readonly=True)  # READ-ONLY : lire ne modifie jamais la boîte
            # On cherche/récupère par UID (identifiant STABLE) plutôt que par numéro de séquence :
            # l'UID stocké servira ensuite à agir au bon endroit (marquer lu / déplacer / supprimer),
            # même si des messages ont été retirés entre-temps.
            typ, data = m.uid("search", None, "ALL")
            if typ != "OK":
                return []
            uids = data[0].split()[-limite:]  # les plus récents
            # S287 : le courrier d'une entreprise ne doit pas disparaître sous le courrier perso.
            for adresse in adresses:
                for champ in ("TO", "CC"):
                    typ, trouves = m.uid("search", None, champ, f'"{adresse}"')
                    if typ == "OK" and trouves[0]:
                        uids += [u for u in trouves[0].split()[-limite:] if u not in uids]
            uids.sort(key=int)
            out: list[dict] = []
            for uid in reversed(uids):
                typ, fetched = m.uid("fetch", uid, "(BODY.PEEK[] FLAGS)")  # PEEK = ne pose pas \Seen
                if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
                    continue
                flags = b""
                if len(fetched) > 1 and isinstance(fetched[-1], bytes):
                    flags = fetched[-1]
                elif isinstance(fetched[0][0], bytes):
                    flags = fetched[0][0]
                msg = email.message_from_bytes(fetched[0][1])
                nom, adresse = email.utils.parseaddr(_decoder(msg.get("From")))
                corps, corps_html, extrait = _extrait_corps(msg)
                out.append({
                    "id": uid.decode(),
                    "de": adresse,
                    "de_nom": nom or adresse,
                    "sujet": _decoder(msg.get("Subject")),
                    "destinataires": _destinataires(msg),
                    "message_id": (msg.get("Message-ID") or "").strip(),
                    "date": _date_iso(msg.get("Date")),
                    "extrait": extrait,
                    "corps": corps,
                    "corps_html": corps_html,
                    "lu": b"\\Seen" in flags,
                    "dossier": dossier,
                    "source": "imap",
                })
            return out
        finally:
            _fermer(m)

    # ── Actions d'écriture (lecture-écriture, par UID) ───────────────────────
    def marquer_lu(self, uid: str, lu: bool = True, dossier: str = "INBOX") -> bool:
        """Pose (lu=True) ou retire (lu=False) le drapeau \\Seen sur le serveur, par UID. True si OK."""
        m = self._connecter()
        try:
            m.select(dossier)  # lecture-écriture (pas readonly)
            op = "+FLAGS" if lu else "-FLAGS"
            typ, _ = m.uid("STORE", uid, op, "(\\Seen)")
            return typ == "OK"
        finally:
            _fermer(m)

    def deplacer(self, uid: str, destination: str, dossier: str = "INBOX") -> bool:
        """Déplace un message (par UID) du dossier source vers `destination`. True si OK."""
        m = self._connecter()
        try:
            m.select(dossier)
            return _move(m, uid, destination)
        finally:
            _fermer(m)

    def supprimer(self, uid: str, dossier: str = "INBOX") -> bool:
        """« Supprimer » = mettre à la CORBEILLE (réversible côté serveur), en visant d'abord le
        dossier corbeille annoncé par le serveur (special-use \\Trash, RFC 6154), puis des noms
        usuels. En dernier recours seulement : marque \\Deleted + EXPUNGE (suppression définitive)."""
        m = self._connecter()
        try:
            m.select(dossier)
            for corbeille in self._corbeilles(m):
                if _move(m, uid, corbeille):
                    return True
            # Aucune corbeille atteignable : suppression définitive.
            typ, _ = m.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
            if typ != "OK":
                return False
            m.expunge()
            return True
        finally:
            _fermer(m)

    def _corbeilles(self, m: imaplib.IMAP4_SSL) -> list[str]:
        """Noms candidats de corbeille : d'abord le(s) dossier(s) \\Trash special-use annoncé(s)
        par le serveur, puis des noms usuels (multi-fournisseurs/langues) en repli."""
        noms: list[str] = []
        try:
            typ, boites = m.list()
            if typ == "OK":
                for ligne in boites or []:
                    s = (ligne.decode("utf-8", "replace")
                         if isinstance(ligne, (bytes, bytearray)) else str(ligne))
                    if "\\Trash" in s:
                        nom = s.rsplit(" ", 1)[-1].strip().strip('"')
                        if nom and nom not in noms:
                            noms.append(nom)
        except Exception:  # noqa: BLE001 — un LIST capricieux ne doit pas bloquer la suppression
            pass
        for n in _CORBEILLES:
            if n not in noms:
                noms.append(n)
        return noms


# Noms de corbeille usuels (repli si le serveur n'annonce pas de special-use \Trash).
_CORBEILLES = ("Trash", "[Gmail]/Trash", "[Gmail]/Corbeille", "Deleted", "Deleted Items",
               "Deleted Messages", "Corbeille")


def _fermer(m: imaplib.IMAP4_SSL) -> None:
    try:
        m.logout()
    except Exception:  # noqa: BLE001 — fermeture best-effort
        pass


def _move(m: imaplib.IMAP4_SSL, uid: str, destination: str) -> bool:
    """Déplace un message (par UID) vers `destination` : UID MOVE (RFC 6851) si le serveur le
    supporte (Gmail/Outlook le font), sinon repli COPY + \\Deleted + EXPUNGE. True si OK.
    Un dossier de destination inexistant → COPY renvoie « NO » → False (sans rien casser)."""
    try:
        typ, _ = m.uid("MOVE", uid, destination)
        if typ == "OK":
            return True
    except imaplib.IMAP4.error:
        pass  # serveur sans capacité MOVE : on retombe sur COPY
    typ, _ = m.uid("COPY", uid, destination)
    if typ != "OK":
        return False
    m.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
    m.expunge()
    return True


def _date_iso(brut) -> str:
    """En-tête Date → ISO 8601 (UTC). Vide si illisible."""
    try:
        dt = email.utils.parsedate_to_datetime(brut)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:  # noqa: BLE001
        return ""


# ── Sélection du fournisseur ─────────────────────────────────────────────────
def fournisseur_pour(compte: dict | None):
    """Compte IMAP complet → `Imap` (réel) ; sinon → `Mock` (boîte simulée honnête)."""
    if compte and compte.get("host") and compte.get("utilisateur") and compte.get("mot_de_passe"):
        return Imap(compte)
    return Mock()


def etat_config(compte: dict | None) -> dict:
    """État HONNÊTE de la boîte (jamais d'identifiant en clair). Sert /config et le bandeau UI."""
    if compte and compte.get("host"):
        return {"configure": True, "fournisseur": "imap", "hote": compte["host"],
                "utilisateur": _masquer(compte.get("utilisateur", "")),
                "message": f"Boîte IMAP réelle ({compte['host']}), lecture seule."}
    return {"configure": False, "fournisseur": "mock",
            "message": "Aucun compte connecté : boîte SIMULÉE (mock), aucune connexion réseau."}


def _masquer(adresse: str) -> str:
    """a***@domaine.fr — assez pour reconnaître, pas assez pour fuiter."""
    if "@" not in adresse:
        return "***"
    avant, apres = adresse.split("@", 1)
    return (avant[:1] + "***") + "@" + apres
