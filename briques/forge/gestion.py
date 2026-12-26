"""S265 lot 4 — gestion complète de Forge par l'assistant, pilotée par UNE table.

Pourquoi une table plutôt que 100 fonctions écrites à la main : chaque capacité est un
proxy fin « route adaptateur → route du core », et ce qui varie (chemin, champs admis,
sensibilité, description) est de la donnée. La même table produit :
  • les routes de l'adaptateur (`enregistrer`) ;
  • les entrées du manifeste (`entrees_manifeste`, lancé par `python gestion.py`) ;
et `test_gestion_s265.py` vérifie qu'elles ne divergent pas (le Cœur ne voit que le
manifeste, le core ne voit que les routes : un écart = une capacité morte).

Toutes les routes vivent sous `/gestion/…` : aucune collision avec les routes historiques
de l'adaptateur (dont `/ventures/{vid}` interne, volontairement hors assistant depuis S230).

Garde-fous communs (appliqués à TOUTES les routes de la table) :
  • liste blanche de champs : un champ inconnu n'est jamais transmis au core ;
  • identifiants de chemin bornés (`[\\w-]{1,64}`) : pas de `..` ni de caractère exotique
    qui ferait atterrir l'appel sur une autre route du core ;
  • secrets masqués dans toutes les réponses (clés `password`, `secret`, `token`, `api_key`,
    `ssh_key`…, à n'importe quelle profondeur) ;
  • `fixe` : valeurs imposées par l'adaptateur (ex. déploiement limité au parc géré).
"""
from __future__ import annotations

import inspect
import json
import re
from dataclasses import dataclass, field

from fastapi import Body, HTTPException, Query, Request

PREFIXE = "/gestion"
_TYPES = {"s": "string", "i": "integer", "f": "number", "b": "boolean", "a": "array", "o": "object"}
_ID = re.compile(r"^[\w-]{1,64}$")
_SECRET = re.compile(r"(password|passwd|secret|token|api[_-]?key|ssh[_-]?key|private[_-]?key)", re.I)


@dataclass
class Spec:
    nom: str
    m: str                       # méthode exposée par l'adaptateur (GET | POST | DELETE)
    chemin: str                  # chemin adaptateur, relatif à /gestion
    core_m: str                  # méthode appelée sur le core
    core: str                    # chemin du core (sans /api), mêmes {placeholders}
    desc: str
    champs: str = ""             # mini-DSL « nom*:s autre:i » (* = requis)
    query: str = ""              # paramètres de requête admis (GET)
    sens: str | None = None      # lecture | reversible | donnees | destructif
    action: bool = True
    enums: dict = field(default_factory=dict)
    fixe: dict = field(default_factory=dict)      # champs imposés (jamais fournis par le LLM)
    injecte: dict = field(default_factory=dict)   # {champ du corps: placeholder du chemin}
    timeout: float = 20
    entreprise: str | bool = False   # S287 : ouverte dans une entreprise (cf. portee.py)
    modif: bool = False          # exige au moins un champ (PATCH/PUT partiel)
    relayer: bool = False        # le motif d'un refus est rendu à l'assistant
    ids: dict = field(default_factory=dict)       # description des placeholders

    def champs_parses(self) -> dict:
        out = {}
        for tok in self.champs.split():
            nom, t = tok.split(":")
            out[nom.rstrip("*")] = (_TYPES[t], nom.endswith("*"))
        return out

    def placeholders(self) -> list[str]:
        return re.findall(r"\{(\w+)\}", self.chemin)

    def params_manifeste(self) -> dict:
        p = {}
        for ph in self.placeholders():
            p[ph] = {"type": "string", "description": self.ids.get(ph, "Identifiant (via la capacité de liste correspondante)."),
                     "requis": True}
        for nom, (t, req) in self.champs_parses().items():
            d = {"type": t}
            if nom in self.enums:
                d["enum"] = self.enums[nom]
            if req:
                d["requis"] = True
            p[nom] = d
        for q in self.query.split():
            p[q] = {"type": "string"}
        return p

    def entree_manifeste(self) -> dict:
        c = {"nom": self.nom, "description": self.desc, "methode": self.m,
             "chemin": PREFIXE + self.chemin, "params": self.params_manifeste(), "action": self.action}
        if self.sens and self.sens != "lecture":
            c["sensibilite"] = self.sens
        c["niveau"] = 1
        if self.entreprise:
            c["entreprise"] = self.entreprise
        if self.relayer:
            c["relayer_erreurs"] = True
        return c


# ── Fabriques de lignes ───────────────────────────────────────────────────────────

def lire(nom, chemin, core, desc, query="", ids=None, **kw):
    return Spec(nom, "GET", chemin, "GET", core, desc + " Lecture seule.", query=query,
                action=False, ids=ids or {}, **kw)


def creer(nom, chemin, core, champs, desc, sens="reversible", **kw):
    return Spec(nom, "POST", chemin, "POST", core, desc + " ACTION.", champs=champs, sens=sens, **kw)


def modifier(nom, chemin, core, champs, desc, sens="reversible", core_m="PATCH", **kw):
    return Spec(nom, "POST", chemin, core_m, core,
                desc + " Ne passe que les champs à changer. ACTION.", champs=champs, sens=sens,
                modif=True, **kw)


def supprimer(nom, chemin, core, desc, champs="", **kw):
    return Spec(nom, "DELETE", chemin, "DELETE", core,
                desc + " Irréversible. ACTION destructive.", champs=champs, sens="destructif", **kw)


def generer(nom, chemin, core, champs, desc, **kw):
    """Génération par LLM sans écriture dans Forge : traitée comme une lecture (pas de gate)."""
    return Spec(nom, "POST", chemin, "POST", core, desc + " N'écrit rien dans Forge.", champs=champs,
                action=False, timeout=120, **kw)


ID_POLE = {"pole_id": "Id du pôle (via forge_poles_lister)."}
POLE_TYPES = ["finance", "marketing", "sales", "ops", "legal", "custom", "dev"]
NIV = ["local", "medium", "api"]

SPECS: list[Spec] = [
    # ── Franchise en base de TVA (S286) — la bascule reste un geste humain, à l'écran ──
    lire("forge_tva_suivi", "/tva/suivi", "/tva/suivi",
         "Franchise de TVA d'une structure : chiffre d'affaires encaissé, seuils, alertes, état (ventureId requis).",
         query="ventureId", entreprise="ventureId"),
    generer("forge_tva_simuler", "/tva/simuler", "/tva/simuler", "ventureId*:s montantHt*:f jour*:s",
            "Simule l'effet d'un encaissement HT à une date (AAAA-MM-JJ) sur les seuils de TVA.", entreprise="ventureId"),
    creer("forge_tva_encaissement_ajouter", "/tva/encaissements", "/tva/encaissements",
          "factureId:s ventureId:s jour*:s montantTtc*:f nature:s moyen:s note:s",
          "Enregistre un paiement reçu, même partiel : sur une facture (factureId) ou hors facture (ventureId).",
          sens="donnees", enums={"nature": ["services", "ventes"]}, entreprise="ventureId"),

    # ── Ventures ──────────────────────────────────────────────────────────────────
    lire("forge_ventures_lister", "/ventures", "/ventures", "Liste les ventures (entreprises/projets) de Forge."),
    lire("forge_venture_lire", "/ventures/{id}", "/ventures/{id}", "Détail d'une venture de Forge (profil entreprise compris).",
         ids={"id": "Id de la venture (via forge_ventures_lister)."}, entreprise="id"),
    lire("forge_venture_dossier", "/ventures/{id}/dossier", "/ventures/{id}/dossier",
         "Dossier complet d'une venture : pôles, contrats, CRM, documents, état de l'audit.",
         ids={"id": "Id de la venture."}, entreprise="id"),
    creer("forge_venture_creer", "/ventures", "/ventures", "nom*:s description:s emoji:s couleur:s type:s",
          "Crée une venture dans Forge (type 'own' = la sienne, 'audit' = dossier client).", enums={"type": ["own", "audit"]}),
    modifier("forge_venture_modifier", "/ventures/{id}/modifier", "/ventures/{id}",
             "nom:s description:s emoji:s couleur:s statut:s geoObjectId:s auditId:s profilEntreprise:o",
             "Modifie une venture (nom, description, statut actif/archive/livre, profil entreprise…).",
             enums={"statut": ["actif", "archive", "livre"]}, ids={"id": "Id de la venture."}),
    Spec("forge_venture_suppression_demander", "POST", "/ventures/{id}/suppression-demande", "POST",
         "/ventures/{id}/delete-request",
         "1re étape de suppression d'une venture : Forge envoie par e-mail au PROPRIÉTAIRE un code à 6 chiffres (valable 15 min). "
         "Ne supprime rien. À enchaîner avec forge_venture_supprimer. ACTION.", sens="donnees",
         ids={"id": "Id de la venture."}),
    supprimer("forge_venture_supprimer", "/ventures/{id}", "/ventures/{id}",
              "Supprime une venture ET tout ce qu'elle contient. Exige le code à 6 chiffres reçu par e-mail par le propriétaire "
              "(après forge_venture_suppression_demander) : demande-le à l'utilisateur, ne le devine jamais.",
              champs="code*:s", ids={"id": "Id de la venture."}),
    lire("forge_venture_poles", "/ventures/{id}/poles", "/ventures/{id}/poles", "Liste les pôles d'une venture.",
         ids={"id": "Id de la venture."}, entreprise="id"),
    creer("forge_venture_pole_creer", "/ventures/{id}/poles", "/ventures/{id}/poles",
          "nom*:s description:s emoji:s couleur:s type:s", "Crée un pôle (département) dans une venture.",
          enums={"type": POLE_TYPES}, ids={"id": "Id de la venture."}, entreprise="id"),

    # ── Pôles ─────────────────────────────────────────────────────────────────────
    lire("forge_pole_lire", "/poles/{id}", "/poles/{id}", "Détail d'un pôle de Forge.", ids={"id": "Id du pôle (via forge_poles_lister)."}, entreprise=True),
    creer("forge_pole_creer", "/poles", "/poles", "nom*:s description:s emoji:s couleur:s type:s ventureId*:s",
          "Crée un pôle rattaché à une venture.", enums={"type": POLE_TYPES}),
    modifier("forge_pole_modifier", "/poles/{id}/modifier", "/poles/{id}", "nom:s description:s emoji:s couleur:s type:s ventureId:s",
             "Modifie un pôle (nom, emoji, couleur, type, venture de rattachement).", enums={"type": POLE_TYPES},
             ids={"id": "Id du pôle."}),
    supprimer("forge_pole_supprimer", "/poles/{id}", "/poles/{id}", "Supprime un pôle de Forge et ce qui lui est rattaché.",
              ids={"id": "Id du pôle."}),

    # ── Agents : autonomie, retours, exécutions, score ────────────────────────────
    lire("forge_agent_autonomie_lire", "/agents/{id}/autonomie", "/agents/{id}/autonomy",
         "Niveau d'autonomie d'un agent Forge (N0 = rien sans validation … N3 = autonome).", ids={"id": "Id de l'agent."}),
    Spec("forge_agent_autonomie_definir", "POST", "/agents/{id}/autonomie", "PUT", "/agents/{id}/autonomy",
         "Règle l'autonomie d'un agent Forge : N0 (tout validé) à N3 (autonome), horaires permis, dépassement autorisé. "
         "RÉGLAGE DE SÉCURITÉ : monter le niveau donne plus de pouvoir à l'agent. ACTION.",
         champs="niveau*:s horaires:s overrideOk:b", sens="destructif", enums={"niveau": ["N0", "N1", "N2", "N3"]},
         ids={"id": "Id de l'agent."}),
    lire("forge_agent_retours", "/agents/{id}/retours", "/agents/{id}/feedback", "Retours (notes 1-5 + commentaires) donnés à un agent.",
         ids={"id": "Id de l'agent."}),
    creer("forge_agent_retour_ajouter", "/agents/{id}/retours", "/agents/{id}/feedback", "rating*:i commentaire:s",
          "Note le travail d'un agent (rating 1 à 5) avec un commentaire.", ids={"id": "Id de l'agent."}),
    lire("forge_agent_executions", "/agents/{id}/executions", "/agents/{id}/runs", "Historique des exécutions d'un agent (entrée, sortie, tokens, durée).",
         ids={"id": "Id de l'agent."}),
    creer("forge_agent_execution_creer", "/agents/{id}/executions", "/agents/{id}/runs", "input*:s poleId:s",
          "Enregistre une exécution d'agent dans l'historique (suivi). Pour FAIRE travailler un agent, utilise forge_lancer_agent.",
          ids={"id": "Id de l'agent."}),
    modifier("forge_agent_execution_maj", "/executions/{id}/modifier", "/agent-runs/{id}", "statut:s output:s tokensIn:i tokensOut:i dureeMs:i",
             "Met à jour une exécution d'agent (statut, sortie, consommation).", ids={"id": "Id de l'exécution (via forge_agent_executions)."}),
    lire("forge_agent_score_lire", "/agents/{id}/score", "/agents/{id}/score", "Score de confiance et niveau de risque d'un agent.",
         ids={"id": "Id de l'agent."}),
    Spec("forge_agent_score_definir", "POST", "/agents/{id}/score", "PUT", "/agents/{id}/score",
         "Fixe le score de confiance (0-1), le niveau de risque et le retour d'expérience d'un agent. ACTION.",
         champs="confianceScore:f riskLevel:s retroFeedback:s", sens="donnees", modif=True, ids={"id": "Id de l'agent."}),

    # ── Personnalités, compétences, gabarits ──────────────────────────────────────
    lire("forge_personnalites_lister", "/personnalites", "/personalities", "Liste les personnalités d'agents (ton, consignes système)."),
    creer("forge_personnalite_creer", "/personnalites", "/personalities", "label*:s emoji:s description:s systemPrompt:s",
          "Crée une personnalité d'agent (libellé + consigne système)."),
    modifier("forge_personnalite_modifier", "/personnalites/{id}/modifier", "/personalities/{id}", "label:s emoji:s description:s systemPrompt:s",
             "Modifie une personnalité d'agent.", core_m="PUT", ids={"id": "Id de la personnalité."}),
    supprimer("forge_personnalite_supprimer", "/personnalites/{id}", "/personalities/{id}",
              "Supprime une personnalité (les personnalités intégrées ne se suppriment pas).", ids={"id": "Id de la personnalité."}),
    Spec("forge_personnalites_ordonner", "POST", "/personnalites/ordre", "PATCH", "/personalities/reorder",
         "Réordonne les personnalités : liste complète des ids dans le nouvel ordre. ACTION.", champs="ids*:a", sens="reversible"),
    lire("forge_competences_lister", "/competences", "/skills", "Liste les compétences (skills) définies dans Forge."),
    lire("forge_competences_actives", "/competences/actives", "/skills/active", "Liste les compétences actuellement actives dans Forge."),
    creer("forge_competence_creer", "/competences", "/skills", "nom*:s description:s tags:a skillMd*:s actif:b ventureId:s poleId:s",
          "Crée une compétence (skill) : skillMd = ses instructions en Markdown."),
    modifier("forge_competence_modifier", "/competences/{id}/modifier", "/skills/{id}", "nom:s description:s actif:b skillMd:s",
             "Modifie, active ou désactive (actif) une compétence.", ids={"id": "Id de la compétence."}),
    supprimer("forge_competence_supprimer", "/competences/{id}", "/skills/{id}", "Supprime une compétence de Forge.", ids={"id": "Id de la compétence."}),
    lire("forge_gabarits_lister", "/gabarits", "/templates", "Liste les gabarits de contenu de Forge (modèles de documents avec variables).", query="type"),
    creer("forge_gabarit_creer", "/gabarits", "/templates", "nom*:s description:s type:s contenu*:s variables:a public:b",
          "Crée un gabarit de contenu (variables = liste de noms)."),
    modifier("forge_gabarit_modifier", "/gabarits/{id}/modifier", "/templates/{id}", "nom:s description:s contenu:s variables:a public:b",
             "Modifie un gabarit de contenu.", ids={"id": "Id du gabarit."}),
    supprimer("forge_gabarit_supprimer", "/gabarits/{id}", "/templates/{id}", "Supprime un gabarit de contenu.", ids={"id": "Id du gabarit."}),

    # ── Orchestration, conversations, DAG, pipelines ──────────────────────────────
    lire("forge_orchestrations_lister", "/orchestrations", "/orchestrator/sessions", "Liste les sessions d'orchestration multi-agents."),
    creer("forge_orchestration_creer", "/orchestrations", "/orchestrator/sessions", "titre*:s poleId:s agents:a",
          "Crée une session d'orchestration multi-agents (agents = liste d'ids)."),
    modifier("forge_orchestration_modifier", "/orchestrations/{id}/modifier", "/orchestrator/sessions/{id}", "statut:s output:s agents:a",
             "Modifie une session d'orchestration (statut, sortie, agents).", ids={"id": "Id de la session."}),
    supprimer("forge_orchestration_supprimer", "/orchestrations/{id}", "/orchestrator/sessions/{id}", "Supprime une session d'orchestration.",
              ids={"id": "Id de la session."}),
    lire("forge_conversations_lister", "/conversations", "/sessions", "Liste les conversations de Forge, filtrables par pôle ou venture.", query="poleId ventureId"),
    creer("forge_conversation_creer", "/conversations", "/sessions", "name:s poleId:s ventureId:s scope:s",
          "Ouvre une conversation dans Forge (scope : user, pole ou venture).", enums={"scope": ["user", "pole", "venture"]}),
    modifier("forge_conversation_renommer", "/conversations/{id}/renommer", "/sessions/{id}", "name*:s", "Renomme une conversation.",
             ids={"id": "Id de la conversation."}),
    lire("forge_conversation_messages", "/conversations/{id}/messages", "/sessions/{id}/messages", "Messages d'une conversation de Forge.",
         ids={"id": "Id de la conversation."}),
    supprimer("forge_conversation_supprimer", "/conversations/{id}", "/sessions/{id}", "Supprime une conversation et ses messages.",
              ids={"id": "Id de la conversation."}),
    Spec("forge_conversation_envoyer", "POST", "/conversations/{id}/envoyer", "POST", "/chat",
         "Envoie un message dans une conversation de Forge : l'IA du contexte répond (consomme du LLM). ACTION.",
         champs="content*:s provider:s model:s", sens="reversible", injecte={"sessionId": "id"}, timeout=120,
         ids={"id": "Id de la conversation (via forge_conversations_lister)."}),
    lire("forge_dag_lister", "/poles/{pole_id}/dag", "/poles/{pole_id}/dag", "Liste les tâches (nœuds) du graphe d'exécution d'un pôle.", ids=ID_POLE),
    creer("forge_dag_noeud_creer", "/poles/{pole_id}/dag", "/poles/{pole_id}/dag",
          "nom*:s description:s agentOwner:s dependances:a criticite:s nodeType:s posX:f posY:f promptText:s",
          "Ajoute un nœud au graphe d'exécution d'un pôle (dependances = ids des nœuds précédents).", ids=ID_POLE),
    modifier("forge_dag_noeud_modifier", "/dag/{id}/modifier", "/dag/{id}",
             "nom:s statut:s agentOwner:s dependances:a criticite:s nodeType:s posX:f posY:f promptText:s",
             "Modifie un nœud du graphe d'exécution.", ids={"id": "Id du nœud (via forge_dag_lister)."}),
    supprimer("forge_dag_noeud_supprimer", "/dag/{id}", "/dag/{id}", "Supprime un nœud du graphe d'exécution.", ids={"id": "Id du nœud."}),
    Spec("forge_dag_lancer", "POST", "/poles/{pole_id}/dag/run", "POST", "/poles/{pole_id}/dag/run",
         "Lance l'exécution du graphe d'un pôle : les agents des nœuds travaillent dans l'ordre des dépendances (consomme du LLM). ACTION.",
         sens="donnees", timeout=180, ids=ID_POLE),
    Spec("forge_dag_importer", "POST", "/poles/{pole_id}/dag/import", "POST", "/poles/{pole_id}/dag/import",
         "Importe un graphe complet (nodes, edges) dans un pôle. Avec clearExisting=true il REMPLACE le graphe actuel. ACTION.",
         champs="nodes*:a edges*:a clearExisting:b", sens="destructif", ids=ID_POLE),
    lire("forge_pipelines_lister", "/pipelines", "/pipeline-templates", "Liste les modèles de pipeline (graphes réutilisables)."),
    creer("forge_pipeline_creer", "/pipelines", "/pipeline-templates", "nom*:s description:s icon:s categorie:s nodes*:s edges*:s",
          "Enregistre un modèle de pipeline (nodes et edges = JSON sérialisé en chaîne)."),
    supprimer("forge_pipeline_supprimer", "/pipelines/{id}", "/pipeline-templates/{id}", "Supprime un modèle de pipeline.", ids={"id": "Id du modèle."}),
    generer("forge_pipeline_assistant", "/pipelines/assistant", "/pipeline-assistant/chat", "messages*:a provider:s model:s",
            "Demande à l'assistant de pipelines de Forge de concevoir/ajuster un graphe (messages = [{role, content}])."),

    # ── Missions d'audit (par pôle) ───────────────────────────────────────────────
    lire("forge_audits_lister", "/poles/{pole_id}/audits", "/poles/{pole_id}/audit", "Liste les missions d'audit d'un pôle.", ids=ID_POLE),
    creer("forge_audit_creer", "/poles/{pole_id}/audits", "/poles/{pole_id}/audit", "titre*:s description:s", "Crée une mission d'audit dans un pôle.", ids=ID_POLE),
    modifier("forge_audit_modifier", "/audits/{id}/modifier", "/audit/{id}", "titre:s description:s statut:s", "Modifie une mission d'audit.",
             ids={"id": "Id de la mission (via forge_audits_lister)."}),
    supprimer("forge_audit_supprimer", "/audits/{id}", "/audit/{id}", "Supprime une mission d'audit.", ids={"id": "Id de la mission."}),
    supprimer("forge_audit_pole_retirer", "/audits/{id}/poles/{pole_id}", "/audit/{id}/poles/{pole_id}", "Retire un pôle d'une mission d'audit.",
              ids={"id": "Id de la mission.", "pole_id": "Id du pôle à retirer."}),
    lire("forge_audit_documents", "/audits/{id}/documents", "/audit/{id}/documents", "Documents d'une mission d'audit.", ids={"id": "Id de la mission."}),
    creer("forge_audit_document_ajouter", "/audits/{id}/documents", "/audit/{id}/documents", "nom*:s type:s contenu*:s analyse:s",
          "Ajoute un document à une mission d'audit.", ids={"id": "Id de la mission."}),
    supprimer("forge_audit_document_supprimer", "/audits/documents/{id}", "/audit/documents/{id}", "Supprime un document d'audit.",
              ids={"id": "Id du document d'audit."}),
    Spec("forge_audit_rapport_generer", "POST", "/audits/{id}/rapport", "POST", "/audit/{id}/generate-report",
         "Génère le rapport d'une mission d'audit : l'IA analyse ses documents et en tire constats et recommandations (consomme du LLM). ACTION.",
         sens="reversible", timeout=180, ids={"id": "Id de la mission."}),
    lire("forge_audit_rapport", "/audits/{id}/rapport", "/audit/{id}/rapport", "Rapport d'une mission d'audit (constats, recommandations).",
         ids={"id": "Id de la mission."}),
    lire("forge_audit_deploiements", "/audits/{id}/deploiements", "/audit/{id}/deployments", "Historique des déploiements d'une mission d'audit.",
         ids={"id": "Id de la mission."}),
    Spec("forge_audit_deployer", "POST", "/audits/{id}/deployer", "POST", "/audit/{id}/deploy",
         "Déploie l'instance d'une mission d'audit sur un serveur du PARC géré (serverId) : provisionne une machine. "
         "Le mode « serveur personnalisé » (clé SSH brute) n'est pas ouvert à l'assistant. ACTION destructive.",
         champs="serverId*:s domainMode*:s domain:s adminEmail*:s adminPassword*:s", sens="destructif",
         enums={"domainMode": ["cloudflare", "manual"]}, fixe={"serverMode": "parc"}, timeout=60, ids={"id": "Id de la mission."}),

    # ── Suivi de pôle : budget, prévisions, incidents, social ─────────────────────
    lire("forge_budget_lister", "/poles/{pole_id}/budget", "/poles/{pole_id}/budget", "Lignes de budget d'un pôle avec totaux (recettes, dépenses).", ids=ID_POLE, entreprise=True),
    creer("forge_budget_ajouter", "/poles/{pole_id}/budget", "/poles/{pole_id}/budget", "label*:s montant*:i type*:s categorie:s date:s",
          "Ajoute une ligne de budget à un pôle (type : 'recette' ou 'depense'). Montant en euros ENTIERS : "
          "s'il y a des centimes, demande quoi noter, n'arrondis jamais toi-même.",
          enums={"type": ["recette", "depense"]}, ids=ID_POLE, entreprise=True, relayer=True),
    supprimer("forge_budget_supprimer", "/budget/{id}", "/budget/{id}", "Supprime une ligne de budget.", ids={"id": "Id de la ligne (via forge_budget_lister)."}, entreprise=True),
    lire("forge_previsions_lister", "/poles/{pole_id}/previsions", "/poles/{pole_id}/forecast", "Prévisions financières d'un pôle.", ids=ID_POLE, entreprise=True),
    creer("forge_prevision_ajouter", "/poles/{pole_id}/previsions", "/poles/{pole_id}/forecast", "anneeMois*:s montant*:f categorie:s type:s source:s",
          "Ajoute une prévision à un pôle (anneeMois au format AAAA-MM).", ids=ID_POLE, entreprise=True),
    supprimer("forge_prevision_supprimer", "/previsions/{id}", "/forecast/{id}", "Supprime une prévision.", ids={"id": "Id de la prévision."}, entreprise=True),
    lire("forge_incidents_lister", "/poles/{pole_id}/incidents", "/poles/{pole_id}/incidents", "Incidents d'un pôle.", ids=ID_POLE),
    creer("forge_incident_creer", "/poles/{pole_id}/incidents", "/poles/{pole_id}/incidents", "titre*:s description:s severite:s",
          "Déclare un incident dans un pôle.", enums={"severite": ["critique", "haute", "moyenne", "basse"]}, ids=ID_POLE),
    modifier("forge_incident_modifier", "/incidents/{id}/modifier", "/incidents/{id}", "titre:s description:s severite:s statut:s",
             "Modifie un incident (titre, sévérité, statut).", enums={"severite": ["critique", "haute", "moyenne", "basse"],
                                                                      "statut": ["ouvert", "en_cours", "resolu", "ferme"]},
             ids={"id": "Id de l'incident (via forge_incidents_lister)."}),
    supprimer("forge_incident_supprimer", "/incidents/{id}", "/incidents/{id}", "Supprime un incident.", ids={"id": "Id de l'incident."}),
    lire("forge_social_plateformes", "/social/plateformes", "/social/platforms", "Plateformes de réseaux sociaux gérées par Forge."),
    lire("forge_social_lister", "/poles/{pole_id}/social", "/poles/{pole_id}/social", "Comptes de réseaux sociaux connectés à un pôle (secrets masqués).", ids=ID_POLE),
    creer("forge_social_ajouter", "/poles/{pole_id}/social", "/poles/{pole_id}/social", "platform*:s nom*:s config:o",
          "Rattache un compte de réseau social à un pôle.", sens="donnees", ids=ID_POLE),
    modifier("forge_social_modifier", "/social/{id}/modifier", "/social/{id}", "nom:s actif:b config:o", "Modifie, active ou désactive un compte social.",
             sens="donnees", ids={"id": "Id du compte (via forge_social_lister)."}),
    supprimer("forge_social_supprimer", "/social/{id}", "/social/{id}", "Retire un compte de réseau social.", ids={"id": "Id du compte."}),

    # ── Équipe, équipe dev, staging, SLO ──────────────────────────────────────────
    lire("forge_equipe_lister", "/equipe", "/team", "Membres de l'équipe Forge."),
    creer("forge_equipe_ajouter", "/equipe", "/team", "nom*:s email:s role:s poles:a statut:s", "Ajoute un membre à l'équipe (poles = ids de pôles).", sens="donnees"),
    modifier("forge_equipe_modifier", "/equipe/{id}/modifier", "/team/{id}", "nom:s role:s poles:a statut:s", "Modifie un membre de l'équipe.",
             sens="donnees", ids={"id": "Id du membre (via forge_equipe_lister)."}),
    supprimer("forge_equipe_supprimer", "/equipe/{id}", "/team/{id}", "Retire un membre de l'équipe.", ids={"id": "Id du membre."}),
    lire("forge_dev_taches_lister", "/dev-taches", "/dev-team", "Tâches de l'équipe de développement de Forge, filtrables par statut.", query="statut"),
    creer("forge_dev_tache_creer", "/dev-taches", "/dev-team",
          "titre*:s description:s type:s statut:s priorite:s poleId:s agentIA:s tempsEstime:i assigneA:s deadline:s",
          "Crée une tâche de développement (tempsEstime en heures)."),
    modifier("forge_dev_tache_modifier", "/dev-taches/{id}/modifier", "/dev-team/{id}",
             "titre:s description:s type:s statut:s priorite:s agentIA:s analyseLLM:s assigneA:s", "Modifie une tâche de développement.",
             ids={"id": "Id de la tâche (via forge_dev_taches_lister)."}),
    supprimer("forge_dev_tache_supprimer", "/dev-taches/{id}", "/dev-team/{id}", "Supprime une tâche de développement.", ids={"id": "Id de la tâche."}),
    lire("forge_staging_lister", "/staging", "/staging", "Propositions en zone de staging (contenus en attente de validation, avec score)."),
    creer("forge_staging_proposer", "/staging", "/staging", "contenu*:s scoreMea:f", "Dépose une proposition en zone de staging."),
    modifier("forge_staging_decider", "/staging/{id}/decider", "/staging/{id}", "statut*:s scoreMea:f",
             "Statue sur une proposition de staging (statut : ex. approuve / rejete).", ids={"id": "Id de la proposition."}),
    lire("forge_slo_lister", "/slo", "/slo", "Objectifs de niveau de service (SLO) et score de santé par module."),
    Spec("forge_slo_definir", "POST", "/slo/{module}/definir", "PUT", "/slo/{module}",
         "Fixe l'objectif/mesure d'un module : healthScore, sloTarget, sloCurrent, erreurs24h. ACTION.",
         champs="healthScore:i sloTarget:f sloCurrent:f erreurs24h:i", sens="reversible", modif=True,
         ids={"module": "Nom du module."}),

    # ── Boîte mail IMAP ───────────────────────────────────────────────────────────
    lire("forge_imap_configs", "/imap/configs", "/imap/configs", "Boîtes mail IMAP connectées à Forge (mot de passe jamais renvoyé)."),
    creer("forge_imap_ajouter", "/imap/configs", "/imap/configs", "host*:s email*:s password*:s port:i",
          "Connecte une boîte mail IMAP à Forge (donne accès à ses messages). Le mot de passe est transmis tel quel à Forge, jamais relu.",
          sens="donnees"),
    supprimer("forge_imap_supprimer", "/imap/configs/{id}", "/imap/configs/{id}", "Déconnecte une boîte mail IMAP de Forge.", ids={"id": "Id de la configuration IMAP."}),
    lire("forge_imap_emails", "/imap/emails", "/imap/emails", "E-mails récupérés d'une boîte IMAP (la première si configId absent).", query="configId"),

    # ── Agents spécialisés (génération, sans écriture) ────────────────────────────
    lire("forge_juridique_gabarits", "/juridique/gabarits", "/legal-agent/templates", "Modèles d'actes juridiques proposés par l'agent juridique de Forge."),
    generer("forge_juridique_generer", "/juridique/generer", "/legal-agent/generate", "type*:s parties*:o options:o",
            "L'agent juridique rédige un acte (type d'un gabarit, parties = {nom: …}). Information, pas un conseil juridique."),
    generer("forge_juridique_analyser", "/juridique/analyser", "/legal-agent/analyze", "contenu*:s question:s",
            "L'agent juridique analyse un texte/contrat et répond à une question (risques, clauses). Information, pas un conseil juridique."),
    generer("forge_contenu_generer", "/contenu/generer", "/content-agent/generate", "sujet*:s type:s ton:s longueur:s motsCles:a",
            "L'agent de contenu rédige un texte (article, post…) sur un sujet."),
    generer("forge_seo_analyser", "/seo/analyser", "/seo-agent/analyze", "url*:s poleId:s", "L'agent SEO analyse une page web et propose des améliorations."),
    generer("forge_seo_mots_cles", "/seo/mots-cles", "/seo-agent/keywords", "sujet*:s langue:s", "L'agent SEO propose des mots-clés pour un sujet."),
    generer("forge_prospection_analyser", "/prospection/analyser", "/prospection/analyze", "entreprise*:s secteur:s url:s contact:s",
            "Analyse un prospect (entreprise, secteur, site) : angle d'approche et arguments."),
    generer("forge_prospection_email", "/prospection/email", "/prospection/email", "entreprise*:s contact:s contexte:s produit:s",
            "Rédige un e-mail de prospection (texte seulement : rien n'est envoyé)."),

    # ── Palais de mémoire ─────────────────────────────────────────────────────────
    lire("forge_memoire_taxonomie", "/memoire/taxonomie", "/memory/taxonomy", "Taxonomie du palais de mémoire de Forge (ailes et salles disponibles)."),
    lire("forge_memoire_lister", "/memoire", "/memory", "Souvenirs du palais de mémoire de Forge, filtrables par aile.", query="wing limite"),
    lire("forge_memoire_chercher", "/memoire/recherche", "/memory/search", "Cherche dans le palais de mémoire de Forge (paramètre q requis).", query="q wing limite"),
    creer("forge_memoire_ajouter", "/memoire", "/memory", "contenu*:s wing:s room:s metadata:o", "Grave un souvenir dans le palais de mémoire de Forge."),
    supprimer("forge_memoire_supprimer", "/memoire/{id}", "/memory/{id}", "Efface un souvenir du palais de mémoire.", ids={"id": "Id du souvenir."}),
]

def masquer(valeur):
    """Remplace par '***' toute valeur dont la CLÉ ressemble à un secret, à toute profondeur."""
    if isinstance(valeur, dict):
        return {k: ("***" if _SECRET.search(str(k)) and v not in (None, "") else masquer(v)) for k, v in valeur.items()}
    if isinstance(valeur, list):
        return [masquer(v) for v in valeur]
    if isinstance(valeur, str) and valeur.lstrip()[:1] in ("{", "["):
        # Le core stocke certains blobs (ex. `config` d'un compte social) en JSON SÉRIALISÉ dans
        # une chaîne : constaté LIVE, `"config":"{\"apiKey\": …}"` — on regarde dedans aussi.
        try:
            return json.dumps(masquer(json.loads(valeur)), ensure_ascii=False)
        except ValueError:
            return valeur
    return valeur


def _handler(sp: Spec, passer):
    champs = sp.champs_parses()
    queries = sp.query.split()

    async def h(request: Request, **kw):
        for nom, val in request.path_params.items():
            if not _ID.match(str(val)):
                raise HTTPException(422, f"Identifiant invalide pour « {nom} ».")
        corps = None
        if champs or sp.fixe or sp.injecte:
            brut = kw.get("corps") or {}
            if not isinstance(brut, dict):
                raise HTTPException(422, "Le corps doit être un objet JSON.")
            manquants = [k for k, (_t, req) in champs.items() if req and brut.get(k) in (None, "")]
            if manquants:
                raise HTTPException(422, "Champ(s) requis : " + ", ".join(manquants) + ".")
            corps = {k: brut[k] for k in champs if brut.get(k) is not None}
            for k, v in corps.items():  # jamais d'arrondi silencieux
                if champs[k][0] == "integer" and isinstance(v, float) and not v.is_integer():
                    raise HTTPException(422, f"'{k}' doit être un nombre entier.")
            for k, ok in sp.enums.items():
                if k in corps and corps[k] not in ok:
                    raise HTTPException(422, f"'{k}' doit être l'un de : {', '.join(ok)}.")
            if sp.modif and not corps:
                raise HTTPException(422, "Au moins un champ à modifier parmi : " + ", ".join(champs) + ".")
            corps.update(sp.fixe)
            for k, ph in sp.injecte.items():
                corps[k] = request.path_params[ph]
        params = {q: request.query_params[q] for q in queries if q in request.query_params}
        data = await passer(sp.core_m, "/api" + sp.core.format(**request.path_params), json=corps,
                            params=params or None, timeout=sp.timeout, introuvable="Élément introuvable.")
        if sp.core_m in ("PATCH", "PUT") and not data:
            raise HTTPException(404, "Élément introuvable.")
        data = masquer(data)
        if sp.m == "GET":
            return {"total": len(data), "resultats": data} if isinstance(data, list) else data
        if isinstance(data, list):
            return {"ok": True, "resultats": data}
        return {"ok": True, **data} if isinstance(data, dict) else {"ok": True, "resultat": data}

    # Signature HONNÊTE : FastAPI (et le filet tests/test_contrat_capacites.py) lisent ce que la
    # route accepte réellement — un corps `dict` libre si la capacité a des champs, et un vrai
    # paramètre de requête par nom de `query`.
    params = [inspect.Parameter("request", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Request)]
    if champs or sp.fixe or sp.injecte:
        params.append(inspect.Parameter("corps", inspect.Parameter.KEYWORD_ONLY, annotation=dict,
                                        default=Body(default=None)))
    for q in queries:
        params.append(inspect.Parameter(q, inspect.Parameter.KEYWORD_ONLY, annotation=str | None,
                                        default=Query(default=None)))
    h.__signature__ = inspect.Signature(params)
    return h


def enregistrer(app, passer) -> int:
    """Monte toutes les routes de la table sur l'app FastAPI de l'adaptateur."""
    for sp in SPECS:
        app.add_api_route(PREFIXE + sp.chemin, _handler(sp, passer), methods=[sp.m],
                          name=sp.nom, summary=sp.desc[:90])
    return len(SPECS)


def entrees_manifeste() -> list[dict]:
    return [s.entree_manifeste() for s in SPECS]


if __name__ == "__main__":  # python gestion.py → ajoute/rafraîchit les entrées dans manifest.json
    import pathlib
    p = pathlib.Path(__file__).with_name("manifest.json")
    texte = p.read_text(encoding="utf-8")
    m = json.loads(texte)
    mes_noms = {s.nom for s in SPECS}
    avant = [c for c in m["capacites"] if c["nom"] not in mes_noms]
    # Réécriture ciblée : on conserve tel quel tout ce qui existait, on (ré)ajoute la table en fin de tableau.
    fin = texte.rstrip().rfind("]")
    tete = texte[:fin].rstrip()
    if any(c["nom"] in mes_noms for c in m["capacites"]):
        # déjà présentes : on retire d'abord les anciennes lignes (une capacité par ligne, générées)
        lignes = [l for l in texte.split("\n")
                  if not any(l.lstrip().startswith('{"nom": "%s"' % n) for n in mes_noms)]
        texte = "\n".join(lignes)
        fin = texte.rstrip().rfind("]")
        tete = texte[:fin].rstrip().rstrip(",")
    blocs = ",\n".join("    " + json.dumps(c, ensure_ascii=False) for c in entrees_manifeste())
    p.write_text(tete + ",\n" + blocs + "\n  " + texte[fin:], encoding="utf-8")
    print(len(json.loads(p.read_text())["capacites"]), "capacités")
