"""Outils de l'assistant du Cœur (Sprints S7/S8).

L'assistant n'est pas cantonné à l'usine : il sert **toute la solution**. Chaque
outil est une spec function-calling + un répartiteur `executer(nom, args)` qui
appelle les **contrats HTTP existants** des briques (Ingestion, Audit, Générateur,
Données, Mémoire) et les fonctions internes du Cœur (orchestrateur, cycle de vie).
Aucune logique métier n'est réécrite.

Familles :
  • LECTURE : consulter l'état (entreprises, documents, apps, données, mémoire,
    santé des briques).
  • ACTION  : livrer/décrocher/reprendre une entreprise, ingérer un document,
    créer un enregistrement, mémoriser un souvenir. Toute action est **gardée par
    confirmation** : refus tant que `confirme=true` n'est pas passé, et message de
    confirmation renvoyé au modèle pour qu'il demande l'accord de l'utilisateur.
"""

import asyncio
import json
import logging
import math
import os
import re
import uuid

import httpx

import agenda
import approbations
import approbations_canal
import catalogue
import conscience
import cycle_de_vie
import droits
import entreprises
import orchestrateur
import sommeil


# ── Catalogue (specs function-calling) ───────────────────────────────────────

def _p(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required}


OUTILS: list[dict] = [
    # — ENTREPRISE (S289) : présentés seulement quand on travaille dans une entreprise —
    {"type": "function", "function": {
        "name": "entreprise_envoyer_pdf",
        "description": "Envoie dans la conversation le PDF d'un devis ou d'une facture de l'entreprise. Id via forge_factures_lister.",
        "parameters": _p({"document_id": {"type": "string"}}, ["document_id"])}},
    {"type": "function", "function": {
        "name": "entreprise_documents_lister",
        "description": "Liste les fichiers et photos rangés dans l'entreprise (reçus par le bot), les plus récents d'abord.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "entreprise_document_lire",
        "description": "Lit le texte d'un fichier ou d'une photo de l'entreprise. Id via entreprise_documents_lister.",
        "parameters": _p({"document_id": {"type": "string"}}, ["document_id"])}},
    {"type": "function", "function": {
        "name": "entreprise_document_envoyer",
        "description": "Renvoie dans la conversation le fichier ou la photo d'origine. Id via entreprise_documents_lister.",
        "parameters": _p({"document_id": {"type": "string"}}, ["document_id"])}},
    # — LECTURE —
    {"type": "function", "function": {
        "name": "lister_entreprises",
        "description": "Liste les entreprises livrées et leur statut (livree, decrochee, en_cours, erreur). À appeler en premier pour retrouver l'identifiant (livraison_id) avant toute action.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "details_entreprise",
        "description": "Détail d'une entreprise : étapes, app, audit, dossier, erreurs.",
        "parameters": _p({"livraison_id": {"type": "string"}}, ["livraison_id"])}},
    {"type": "function", "function": {
        "name": "etat_briques",
        "description": "Liste les briques de la solution (Ingestion, Audit, Générateur, Données, Mémoire…) et leur santé.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "brique_etat",
        "description": "État de sommeil des briques qui peuvent dormir (eveillee, endormie, demarrage, inconnue). "
                       "Sans paramètre : toutes ; avec `brique` : une seule. Lecture seule.",
        "parameters": _p({"brique": {"type": "string", "description": "Nom de la brique qui dort (voir brique_etat sans paramètre). Un nom d'outil (ex. video_resumer) est accepté et traduit en sa brique."}}, [])}},
    {"type": "function", "function": {
        "name": "brique_reveiller",
        "description": "Réveille une brique endormie et attend qu'elle soit prête (quelques secondes). "
                       "Inutile avant d'appeler un de ses outils : le Cœur la réveille tout seul.",
        "parameters": _p({"brique": {"type": "string", "description": "Nom de la brique à réveiller."}}, ["brique"])}},
    {"type": "function", "function": {
        "name": "brique_endormir",
        "description": "Endort une brique peu utilisée pour libérer de la RAM (elle se réveille à la prochaine "
                       "demande). Réservé à l'admin du cerveau. Refusé pour les briques vitales (Cœur, Gateway, "
                       "Keycloak, mémoire, agenda) et celles qui n'ont pas opté pour le sommeil.",
        "parameters": _p({"brique": {"type": "string", "description": "Nom de la brique à endormir."}}, ["brique"])}},
    {"type": "function", "function": {
        "name": "declencheur_lister",
        "description": "Liste tes déclencheurs entrants (webhooks qui te signalent un évènement d'un système externe : "
                       "CI, formulaire, capteur…) : nom, dernière réception, nombre. Lecture seule, secrets jamais affichés.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "declencheur_creer",
        "description": "Crée un déclencheur entrant : une URL + un secret qu'un système externe appelle pour te "
                       "notifier (rappel 🔔 + message Telegram). Le secret n'est montré qu'une fois.",
        "parameters": _p({"nom": {"type": "string", "description": "Libellé court, ex. « build CI »."},
                          "confirme": {"type": "boolean"}}, ["nom"])}},
    {"type": "function", "function": {
        "name": "declencheur_supprimer",
        "description": "Supprime un déclencheur entrant (son secret cesse aussitôt de fonctionner).",
        "parameters": _p({"id": {"type": "string", "description": "Identifiant (voir declencheur_lister)."},
                          "confirme": {"type": "boolean"}}, ["id"])}},
    {"type": "function", "function": {
        "name": "modeles_disponibles",
        "description": "Modèles LLM : sans paramètre, ta tête actuelle, les modèles par tâche (code, raisonnement, "
                       "redaction, long) et les modèles ajoutés ; avec `fournisseur` (zai, mistral, openrouter, groq, "
                       "anthropic, openai, gemini, deepseek, together, fireworks, xai, cohere), la liste À JOUR de ses "
                       "modèles de chat. Lecture seule.",
        "parameters": _p({"fournisseur": {"type": "string", "description": "Ex. zai, mistral."}}, [])}},
    {"type": "function", "function": {
        "name": "modele_choisir",
        "description": "Choisit un modèle : l'ajoute à la Gateway s'il n'y est pas, le TESTE (retiré s'il ne répond "
                       "pas), puis l'utilise `pour` « assistant » (ta tête) ou pour une tâche (code, raisonnement, "
                       "redaction, long) — il sera alors pris automatiquement pour ce type de demande. Appelle d'abord "
                       "modeles_disponibles(fournisseur=…) pour prendre un identifiant réel. Sans fournisseur ni modèle, "
                       "avec une tâche : retire l'association. Réservé à l'admin du cerveau.",
        "parameters": _p({"fournisseur": {"type": "string"}, "modele": {"type": "string",
                         "description": "Identifiant chez le fournisseur, ex. glm-5.3."},
                         "pour": {"type": "string", "description": "assistant (défaut) | code | raisonnement | redaction | long"}}, [])}},
    {"type": "function", "function": {
        "name": "mes_capacites",
        "description": "Décris-toi JUSTE : ta propre anatomie (tes organes/briques) et la "
                       "liste exacte de tes outils. À appeler AVANT de répondre à « que sais-tu "
                       "faire ? », « qui es-tu ? », « comment es-tu fait ? » — réponds depuis ce "
                       "résultat, n'invente aucun organe ni pouvoir. Lecture seule.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "mes_intentions",
        "description": "Présente ce que tu sais faire PAR INTENTION (domaines > cartes « tâche humaine »), "
                       "avec les capacités rattachées à chaque carte et les MANQUES (cartes sans capacité). "
                       "À appeler pour « que sais-tu faire ? », « peux-tu… ? », ou quand aucun outil ne "
                       "semble couvrir une demande : dis honnêtement que c'est un manque plutôt que d'inventer. "
                       "`domaine` (optionnel) restreint à un domaine. Lecture seule.",
        "parameters": _p({"domaine": {"type": "string", "description": "Domaine à détailler (optionnel)."}}, [])}},
    {"type": "function", "function": {
        "name": "graphe_rafraichir",
        "description": "Recharge le graphe d'apprentissage mémoires↔capacités depuis la brique mémoire. "
                       "Utile après avoir ajouté des souvenirs importants pour que le routage en tienne "
                       "compte immédiatement sans redémarrer le Cœur. Lecture seule (pas d'effet de bord).",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "coagent_lancer",
        "description": "Lance un CO-AGENT autonome (ton « lobe frontal ») pour mener un "
                       "objectif MULTI-ÉTAPES en profondeur, sans repasser par l'utilisateur à "
                       "chaque étape (ex. « fais le tour de toutes les entreprises et propose un "
                       "plan », « croise les documents et l'agenda pour préparer la semaine »). Il "
                       "travaille en LECTURE SEULE (il observe, il n'agit pas) et rend une "
                       "SYNTHÈSE. Réserve-le aux tâches qui demandent plusieurs consultations "
                       "enchaînées ; pour une question simple, réponds directement.",
        "parameters": _p({
            "objectif": {"type": "string", "description": "L'objectif précis à mener à terme, en une phrase claire."},
            "budget_tokens": {"type": "integer", "description": "Plafond de tokens pour borner le coût (optionnel ; défaut raisonnable)."},
            "max_etapes": {"type": "integer", "description": "Plafond d'étapes de réflexion (optionnel)."},
        }, ["objectif"])}},
    {"type": "function", "function": {
        "name": "amelioration_etat",
        "description": "Où en est ton AUTO-AMÉLIORATION (S69/S70). Renvoie l'addendum de "
                       "prompt ACTIF, les propositions d'amélioration de prompt en attente "
                       "(avec statut et id) et les brouillons de CAPACITÉS proposés par le "
                       "Curator. À appeler avant « où en est ton amélioration ? », « as-tu "
                       "des propositions à valider ? » et AVANT toute décision (pour "
                       "récupérer les id). Lecture seule.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "chercher_documents",
        "description": "Cherche dans TOUS les documents : Forge (documents et base de connaissances), documents ingérés et mémoire. Avec q : références exactes (numéros, codes, expressions entre guillemets) en tête, puis mots et sens ; les fautes de frappe sont tolérées ; la réponse signale les sources indisponibles et, dans `recherche_par_le_sens_indisponible`, les sources dont la recherche par le sens est momentanément coupée (seuls les mots ont été cherchés) ; Ingestion, qui ne fait que du plein texte, n'en fait pas partie. Sans q : liste les documents ingérés, filtrables par catégorie, projet ou entreprise. Lecture seule.",
        "parameters": _p({
            "q": {"type": "string", "description": "Termes recherchés (optionnel ; sans q, listage filtré)."},
            "limite": {"type": "integer", "description": "Nombre maximum de résultats avec q (défaut 10, maximum 50)."},
            "categorie": {"type": "string", "description": "Sans q : filtre par catégorie (devis, facture, contrat…)."},
            "projet": {"type": "string", "description": "Sans q : filtre par dossier de projet (ex. « prochain sprint »)."},
            "entreprise_id": {"type": "string", "description": "Sans q : filtre par entreprise rattachée (livraison_id)."},
        }, [])}},
    {"type": "function", "function": {
        "name": "lister_dossiers",
        "description": "Liste les dossiers de documents : projets et catégories, avec le nombre de documents dans chacun.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "lire_document",
        "description": "Lit le texte extrait d'un document ingéré.",
        "parameters": _p({"doc_id": {"type": "string"}}, ["doc_id"])}},
    {"type": "function", "function": {
        "name": "lister_apps",
        "description": "Liste les applications générées (Générateur).",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "consulter_donnees",
        "description": "Résume les enregistrements saisis dans une app (Données) : nombre par entité.",
        "parameters": _p({"app_id": {"type": "string"}}, ["app_id"])}},
    # NB (S168) : les 8 outils d'agenda (consulter/lister/creer_evenement/definir_rappels/
    # deplacer/supprimer/creer_partage/inviter) ne sont PLUS câblés ici — ils sont découverts
    # depuis le manifest agenda (capacités → surface `/service`). Cf. ADR agenda-surface-de-service.

    # — ACTION (gardées par confirmation) —
    {"type": "function", "function": {
        "name": "livrer_entreprise",
        "description": "Lance une livraison (audit→génération) sur les documents déjà ingérés. ACTION : confirme=true requis après accord.",
        "parameters": _p({
            "nom_entreprise": {"type": "string"},
            "persistance": {"type": "string", "enum": ["hebergee", "autonome"]},
            "messagerie": {"type": "boolean"},
            "packager": {"type": "boolean"},
            "confirme": {"type": "boolean"},
        }, ["nom_entreprise"])}},
    {"type": "function", "function": {
        "name": "decrocher_entreprise",
        "description": "Décroche une entreprise (dossier portable + retrait des bases centrales). ACTION DESTRUCTRICE : confirme=true requis après accord.",
        "parameters": _p({"livraison_id": {"type": "string"}, "confirme": {"type": "boolean"}}, ["livraison_id"])}},
    {"type": "function", "function": {
        "name": "reprendre_entreprise",
        "description": "Réinjecte une entreprise décrochée pour la modifier. ACTION : confirme=true requis après accord.",
        "parameters": _p({"livraison_id": {"type": "string"}, "confirme": {"type": "boolean"}}, ["livraison_id"])}},
    {"type": "function", "function": {
        "name": "ingerer_document",
        "description": "Ingère un document depuis une URL. ACTION : confirme=true requis après accord.",
        "parameters": _p({"url": {"type": "string"}, "confirme": {"type": "boolean"}}, ["url"])}},
    {"type": "function", "function": {
        "name": "classer_document",
        "description": "Range/ajuste le classement d'un document déjà ingéré : catégorie, mots-clés (tags), entreprise rattachée (entreprise_id), dossier de projet, résumé. Ne passe que les champs à changer. ACTION : confirme=true requis après accord.",
        "parameters": _p({
            "doc_id": {"type": "string"},
            "categorie": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "entreprise_id": {"type": "string", "description": "livraison_id de l'entreprise à rattacher."},
            "projet": {"type": "string", "description": "Nom du dossier de projet (ex. « prochain sprint »)."},
            "resume": {"type": "string"},
            "confirme": {"type": "boolean"},
        }, ["doc_id"])}},
    {"type": "function", "function": {
        "name": "creer_enregistrement",
        "description": "Crée un enregistrement dans une app (Données). ACTION : confirme=true requis après accord.",
        "parameters": _p({
            "app_id": {"type": "string"},
            "entite": {"type": "string", "description": "Identifiant de l'entité (ex. devis, chantier)."},
            "donnees": {"type": "object", "description": "Champs de l'enregistrement."},
            "confirme": {"type": "boolean"},
        }, ["app_id", "entite", "donnees"])}},
    # (S168) agenda_creer_evenement / definir_rappels / deplacer / supprimer / creer_partage /
    # inviter : migrés au manifest agenda (surface `/service`). Voir la note plus haut.
    {"type": "function", "function": {
        "name": "timetree_etat",
        "description": "État du pont TimeTree : connecté ? quel calendrier partagé est synchronisé ? À consulter avant de connecter ou synchroniser.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "timetree_connecter",
        "description": "Connecte le compte TimeTree (lecture seule, NON OFFICIEL) pour rapatrier l'agenda partagé. Demande l'email et le mot de passe TimeTree. ASTUCE : il vaut mieux le faire depuis le dashboard que par message (le mot de passe transite dans la conversation). Renvoie la liste des calendriers ; ensuite, choisis-en un via timetree_choisir_calendrier. ACTION (manipule un secret) : confirme=true requis après accord.",
        "parameters": _p({
            "email": {"type": "string", "description": "Email du compte TimeTree."},
            "password": {"type": "string", "description": "Mot de passe TimeTree."},
            "calendar_id": {"type": "string", "description": "Id du calendrier partagé à synchroniser (optionnel ; sinon choisir après)."},
            "confirme": {"type": "boolean"},
        }, ["email", "password"])}},
    {"type": "function", "function": {
        "name": "timetree_choisir_calendrier",
        "description": "Choisit le calendrier partagé TimeTree à synchroniser (via un id obtenu de timetree_connecter / timetree_etat).",
        "parameters": _p({
            "calendar_id": {"type": "string"},
        }, ["calendar_id"])}},
    {"type": "function", "function": {
        "name": "timetree_synchroniser",
        "description": "Lance une synchronisation TimeTree → Workplace (pull lecture seule de l'agenda partagé vers le calendrier « TimeTree »). Effet immédiat.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "timetree_deconnecter",
        "description": "Déconnecte TimeTree et purge les identifiants du coffre (révocation). ACTION : confirme=true requis après accord.",
        "parameters": _p({
            "confirme": {"type": "boolean"},
        }, [])}},

    # — TRANSCRIPTION (brique audio→texte souveraine 5980 ; notes d'appel/réunion) —
    {"type": "function", "function": {
        "name": "transcription_etat",
        "description": "État de la brique de transcription : moteur actif, s'il est souverain (Whisper local), si la synthèse de notes (économe gratuit) est dispo, destinations d'archivage. Lecture seule.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "transcription_depuis_url",
        "description": "Transcrit un audio accessible par URL puis en produit des NOTES (résumé, points d'action, décisions, thèmes). Pour « transcris/résume cet enregistrement », « fais le compte-rendu de cet audio ». L'upload d'un fichier ou la capture d'un appel se font dans le front de la brique, pas ici. Lecture seule (ne range rien).",
        "parameters": _p({
            "url": {"type": "string", "description": "URL directe d'un fichier audio (mp3/m4a/wav/webm…)."},
            "langue": {"type": "string", "description": "Langue de sortie des notes (fr, en, es…). Défaut : langue de l'audio."},
            "diarisation": {"type": "boolean", "description": "Identifier les intervenants si le moteur le permet (optionnel)."},
        }, ["url"])}},
    {"type": "function", "function": {
        "name": "transcription_resumer",
        "description": "Transforme un TEXTE déjà transcrit (notes brutes, transcription collée) en notes structurées : résumé, points d'action, décisions, thèmes. Lecture seule.",
        "parameters": _p({
            "texte": {"type": "string", "description": "Le texte à synthétiser."},
            "langue": {"type": "string", "description": "Langue de sortie (fr, en, es…) (optionnel)."},
        }, ["texte"])}},
    {"type": "function", "function": {
        "name": "transcription_destinations",
        "description": "Liste les destinations d'archivage des notes (mémoire souveraine, dossier/drive) et laquelle est par défaut. Lecture seule.",
        "parameters": _p({}, [])}},
    {"type": "function", "function": {
        "name": "transcription_archiver",
        "description": "Range des notes (issues de transcription_depuis_url/transcription_resumer) dans la destination CHOISIE : « memoire » (souverain, défaut) ou « dossier » (fichier .md, ex. dossier synchronisé par un drive). ACTION : confirme=true requis après accord.",
        "parameters": _p({
            "resume": {"type": "string", "description": "Le résumé / corps des notes."},
            "titre": {"type": "string", "description": "Titre des notes (optionnel)."},
            "points_action": {"type": "array", "items": {"type": "string"}, "description": "Points d'action (optionnel)."},
            "decisions": {"type": "array", "items": {"type": "string"}, "description": "Décisions prises (optionnel)."},
            "themes": {"type": "array", "items": {"type": "string"}, "description": "Thèmes/mots-clés (optionnel)."},
            "destination": {"type": "string", "enum": ["memoire", "dossier", "gdrive"], "description": "Où ranger : memoire (souverain, défaut), dossier (.md local/drive synchronisé), gdrive (API Google Drive)."},
            "dossier": {"type": "string", "description": "Chemin du dossier (destination=dossier) ou ID du dossier Drive (destination=gdrive). Sinon valeur par défaut de la brique."},
            "langue": {"type": "string", "description": "Langue des notes (optionnel)."},
            "confirme": {"type": "boolean"},
        }, ["resume"])}},

    # — PERSONNAGES (atelier holistique cosmique, brique 5900) —
    {"type": "function", "function": {
        "name": "personnage_creer_holistique",
        "description": "Crée un personnage HOLISTIQUE (atelier cosmique, brique personnages) à partir d'infos de naissance DICTÉES : prénoms, date, et si possible heure et ville. Renvoie son portrait (archétype, forces, à travailler, pierre d'équilibrage) déduit de plusieurs traditions. Pour « crée-moi un personnage né le… à… », « génère une fiche cosmique pour… ». La simple génération ne stocke RIEN (aucune confirmation). Pour ENREGISTRER la fiche (enregistrer=true) ou l'AJOUTER à une série du Studio (serie_id), c'est une ACTION : confirme=true requis après accord. Récupère un serie_id via studio_series_lister.",
        "parameters": _p({
            "prenoms": {"type": "string", "description": "Prénom(s) du personnage."},
            "nom": {"type": "string", "description": "Nom de famille (optionnel)."},
            "date_naissance": {"type": "string", "description": "Date de naissance au format AAAA-MM-JJ."},
            "heure_naissance": {"type": "string", "description": "Heure de naissance HH:MM (optionnel : affine ascendant / Lune)."},
            "ville": {"type": "string", "description": "Ville de naissance (optionnel : géocodée pour l'astro). Ex. « Toulouse »."},
            "utc_offset": {"type": "number", "description": "Décalage local→UTC à la naissance, en heures (optionnel ; ex. 2 pour l'heure d'été en France)."},
            "enregistrer": {"type": "boolean", "description": "Enregistrer la fiche cosmique (récupérable plus tard). ACTION : confirme=true requis."},
            "serie_id": {"type": "string", "description": "Ajouter le personnage à cette série du Studio (id via studio_series_lister). ACTION : confirme=true requis."},
            "nom_scene": {"type": "string", "description": "Nom de scène à donner dans la série (optionnel : défaut = prénoms). Le nom cosmique d'origine est conservé."},
            "confirme": {"type": "boolean"},
        }, ["prenoms", "date_naissance"])}},
    # — AUTO-AMÉLIORATION (S75) : piloter le cycle S68→S70 en conversation —
    {"type": "function", "function": {
        "name": "curateur_lancer",
        "description": "Lance MAINTENANT un cycle de curation (normalement hebdomadaire) : "
                       "tu te mesures (proprioception) puis tu PROPOSES — sans rien appliquer "
                       "— une amélioration de ton prompt et un brouillon de capacité "
                       "manquante, et tu déposes un digest 🔔. Pour « améliore-toi », « fais "
                       "un tour de curation ». Coûte un peu de calcul. ACTION : confirme=true "
                       "requis après accord.",
        "parameters": _p({"confirme": {"type": "boolean"}}, [])}},
    {"type": "function", "function": {
        "name": "amelioration_evaluer",
        "description": "A/B honnête sur une proposition d'amélioration de prompt : rejoue des "
                       "questions avec/sans l'addendum et note les deux pour éclairer la "
                       "décision. Récupère l'id via amelioration_etat. Coûte du calcul. "
                       "ACTION : confirme=true requis après accord.",
        "parameters": _p({"id": {"type": "string"}, "confirme": {"type": "boolean"}}, ["id"])}},
    {"type": "function", "function": {
        "name": "amelioration_decider",
        "description": "Tranche sur une proposition d'amélioration de PROMPT (le gate humain). "
                       "decision = 'valider' (approuve sans activer), 'appliquer' (active "
                       "vraiment l'addendum → change ton comportement ; vaut "
                       "validation+activation), 'rejeter' (écarte), 'desactiver' (revient au "
                       "prompt fondateur, sans id). Récupère l'id via amelioration_etat. "
                       "ACTION : confirme=true requis après accord.",
        "parameters": _p({
            "decision": {"type": "string", "enum": ["valider", "appliquer", "rejeter", "desactiver"]},
            "id": {"type": "string", "description": "id de la proposition (inutile pour desactiver)."},
            "confirme": {"type": "boolean"},
        }, ["decision"])}},
    {"type": "function", "function": {
        "name": "capacite_decider",
        "description": "Tranche sur un BROUILLON de capacité proposé par le Curator. decision "
                       "= 'retenir' (le garder comme SPÉCIFICATION à implémenter par une "
                       "brique — ça n'active AUCUN outil, c'est honnête) ou 'rejeter'. "
                       "Récupère l'id via amelioration_etat. ACTION : confirme=true requis "
                       "après accord.",
        "parameters": _p({
            "decision": {"type": "string", "enum": ["retenir", "rejeter"]},
            "id": {"type": "string"},
            "confirme": {"type": "boolean"},
        }, ["decision", "id"])}},
]

OUTILS_ACTION = {
    "livrer_entreprise", "decrocher_entreprise", "reprendre_entreprise",
    "ingerer_document", "classer_document", "creer_enregistrement",
    # (S168) agenda_supprimer_evenement / agenda_inviter : gate porté par le manifest
    # (capacité action:true) désormais, plus par cette liste statique.
    "timetree_connecter", "timetree_deconnecter",
    "transcription_archiver",
    "curateur_lancer", "amelioration_evaluer", "amelioration_decider", "capacite_decider",
}


_SPECS_STATIQUES = {o["function"]["name"]: o for o in OUTILS}
_NOMS_STATIQUES = set(_SPECS_STATIQUES)
CAPACITES_DYNAMIQUES = os.getenv("CAPACITES_DYNAMIQUES", "1").lower() not in ("0", "false", "no")


def noms_socle(registre=None) -> set:
    """Noms toujours inclus dans le routage par embeddings : statiques + socle:true dans les manifests."""
    dyn = {nom for nom, cap in _capacites_dynamiques(registre).items() if cap.get("socle")} if registre else set()
    return _NOMS_STATIQUES | dyn
_ALLOWLIST = {s.strip() for s in os.getenv("CAPACITES_ALLOWLIST", "").split(",") if s.strip()}

# ── La porte à divulgation progressive (S90) ─────────────────────────────────
# Pendant de `ToolSearch`/`Skill` de Claude Code : les capacités de NIVEAU ≥ 1 ne sont PAS
# présentées en entier au LLM (corps + schéma) — elles restent « derrière la porte », juste
# listées (nom + description) dans le méta-outil `competence_charger`. Le LLM appelle ce
# méta-outil avec le `nom` voulu : le schéma complet devient appelable au tour suivant. But :
# dégraisser le contexte (et le rendre cacheable) sans amputer les pouvoirs. OFF par défaut
# (`PORTE_PROGRESSIVE`) → tant qu'aucune capacité ne déclare `niveau: 1`, comportement S64
# strictement inchangé.
PORTE_PROGRESSIVE = os.getenv("PORTE_PROGRESSIVE", "0").lower() in ("1", "true", "yes", "on")
META_CHARGER = "competence_charger"


def _capacites_dynamiques(registre) -> dict:
    """Capacités découvertes qui deviennent des outils dynamiques : ``{nom: cap}``.

    N'expose JAMAIS un nom déjà câblé en dur (l'outil statique, plus riche, prime →
    zéro régression), respecte une éventuelle liste blanche ``CAPACITES_ALLOWLIST``, et
    s'éteint entièrement avec ``CAPACITES_DYNAMIQUES=0`` (repli honnête sur les seuls
    outils en dur). En cas de doublon inter-briques, le premier découvert gagne."""
    if not CAPACITES_DYNAMIQUES or registre is None:
        return {}
    out: dict = {}
    for cap in catalogue.collecter_capacites(registre):
        nom = cap["nom"]
        if nom in _NOMS_STATIQUES or nom in out:
            continue
        if _ALLOWLIST and nom not in _ALLOWLIST:
            continue
        out[nom] = cap
    return out


def _spec_depuis_capacite(cap: dict) -> dict:
    """Convertit une capacité du catalogue en spec function-calling OpenAI."""
    props: dict = {}
    requis: list = []
    for nom_p, p in (cap.get("params") or {}).items():
        props[nom_p] = {k: v for k, v in p.items() if k != "requis"}
        if p.get("requis"):
            requis.append(nom_p)
    if cap.get("action"):
        props.setdefault("confirme", {"type": "boolean",
            "description": "Passer true UNIQUEMENT après accord explicite de l'utilisateur."})
    return {"type": "function", "function": {
        "name": cap["nom"], "description": cap.get("description", ""),
        "parameters": _p(props, requis)}}


def _differees(registre, chargees) -> dict:
    """Capacités NIVEAU ≥ 1 encore derrière la porte (non chargées) : ``{nom: cap}``."""
    deja = set(chargees or ())
    return {n: c for n, c in _capacites_dynamiques(registre).items()
            if c.get("niveau", 0) >= 1 and n not in deja}


def _spec_charger(differees: dict) -> dict:
    """Méta-outil `competence_charger` : liste les compétences différées (nom — description)
    dans sa propre description et permet de charger l'une d'elles par son nom (pendant de
    `ToolSearch`). Présenté UNIQUEMENT s'il reste quelque chose derrière la porte."""
    catalogue_txt = " ; ".join(f"{n} — {c.get('description', '') or 'sans description'}"
                               for n, c in sorted(differees.items()))
    return {"type": "function", "function": {
        "name": META_CHARGER,
        "description": (
            "Charge une COMPÉTENCE différée pour pouvoir l'utiliser : son schéma complet "
            "devient appelable au tour SUIVANT. Appelle-moi avec le `nom` EXACT avant "
            "d'employer la compétence voulue. Compétences chargeables : "
            + catalogue_txt + "."),
        "parameters": _p({"nom": {"type": "string",
                                  "description": "Nom exact de la compétence à charger."}},
                         ["nom"])}}


def outils_pour(registre, *, chargees=None, porte: bool = False) -> list[dict]:
    """Liste d'outils présentée au LLM : les outils en dur + les capacités dynamiques.

    C'est la fin du contrat figé : ajouter `capacites` à un manifest suffit pour que
    l'assistant voie un nouvel outil, sans toucher au Cœur.

    `porte=True` (S90) active la divulgation progressive : les capacités de niveau ≥ 1 NON
    présentes dans `chargees` sont retirées et remplacées par le méta-outil `competence_charger`
    (qui les liste). `porte=False` (défaut, ex. Gateway MCP) renvoie TOUT — comportement S64.

    La liste est TRIÉE par nom dans les deux cas : préfixe d'outils stable d'une requête à
    l'autre → cacheable (S90a). Le tri ne change rien fonctionnellement (function-calling)."""
    dyn = _capacites_dynamiques(registre)
    statiques = OUTILS if entreprises.ACTIVE.get() else [
        s for s in OUTILS if s["function"]["name"] not in entreprises.FICHIERS]
    specs = statiques + [_spec_depuis_capacite(c) for c in dyn.values()]
    if porte:
        differees = _differees(registre, chargees)
        if differees:
            specs = [s for s in specs if s["function"]["name"] not in differees]
            specs = specs + [_spec_charger(differees)]
    return sorted(specs, key=lambda s: s["function"]["name"])


def schema_arguments(nom: str, registre) -> dict | None:
    """Schéma des arguments d'un outil (`{type, properties, required}`), ou None si inconnu.

    Sert la validation d'arguments (S221) : c'est la MÊME source que celle présentée au LLM,
    donc valider contre elle ne peut pas diverger du contrat annoncé. Couvre les trois
    origines : outils câblés en dur, méta-outil de la porte (S90), capacités de manifest."""
    spec = _SPECS_STATIQUES.get(nom)
    if spec is not None:
        return spec["function"]["parameters"]
    if nom == META_CHARGER:
        return _spec_charger({})["function"]["parameters"]
    cap = _capacites_dynamiques(registre).get(nom)
    if not cap:
        return None
    spec = _spec_depuis_capacite(cap)
    if entreprises.ACTIVE.get():
        spec = entreprises.adapter_spec(spec, registre)
    return spec["function"]["parameters"]


def est_action(nom: str, registre) -> bool:
    """Outil à effet de bord ? (pastille « action » + gate de confirmation côté UI)."""
    if nom in OUTILS_ACTION:
        return True
    cap = _capacites_dynamiques(registre).get(nom)
    return bool(cap and cap.get("action"))


# Briques dont TOUTES les capacités sont réservées à l'admin du cerveau (revue S240, M3) :
# la brique dev monte le dépôt (donc le .env) en écriture et le socket Docker. Une future
# capacité qui ne commencerait pas par `dev_` reste ainsi couverte.
BRIQUES_RESERVEES_ADMIN = frozenset({"dev"})


def est_reserve_admin(nom: str, registre) -> bool:
    """Outil réservé à l'admin du cerveau : liste et préfixes de `droits.py`, OU capacité
    d'une brique réservée, OU capacité déclarée `"reserve_admin": true` dans son manifest."""
    if droits.est_reserve_admin(nom):
        return True
    cap = _capacites_dynamiques(registre).get(nom)
    return bool(cap and (cap.get("brique") in BRIQUES_RESERVEES_ADMIN or cap.get("reserve_admin")))


def brique_de(nom: str, registre) -> str:
    """Brique d'origine d'un outil, pour le fil d'activité (S165).

    Capacité découverte → la brique déclarante de son manifest ; outil câblé en dur
    (ou nom inconnu) → « cœur » : c'est le Cœur qui l'exécute, pas une brique."""
    cap = _capacites_dynamiques(registre).get(nom)
    return cap["brique"] if cap else "cœur"


# ── Exécution : routage vers les dispatchers par domaine (S115) ──────────────────
import outils_domaines as _dom
# Ré-exports d'API attendus par les tests / autres modules (les helpers vivent dans communs).
from outils_communs import (  # noqa: F401
    _appel_dynamique, _studio_appel, _personnages_appel, _personnage_holistique,
)

_DISPATCHERS = (
    _dom.systeme.dispatch, _dom.amelioration.dispatch, _dom.documents.dispatch,
    _dom.agenda.dispatch, _dom.forge.dispatch, _dom.usine.dispatch,
    _dom.studio.dispatch, _dom.transcription.dispatch, _dom.sommeil.dispatch, _dom.modeles.dispatch,
    _dom.declencheurs.dispatch,
)


# ── Comptage des appels d'outils (S225) ─────────────────────────────────────
# En mémoire vive, remis à zéro au redémarrage — c'est la convention des compteurs
# Prometheus, `rate()` sait le gérer. Sert deux métriques que rien ne donnait avant :
# le taux d'échec PAR capacité, et les capacités jamais appelées (dont on ne saura
# jamais si elles servent tant qu'on ne les compte pas — cf. les 4 capacités MORTES
# découvertes par S210 et les 51 jours de modèles gratuits figés).
_APPELS: dict[str, int] = {}
_ECHECS: dict[str, int] = {}


def compteurs_appels() -> tuple[dict, dict]:
    """(appels, échecs) par nom d'outil depuis le démarrage du processus."""
    return dict(_APPELS), dict(_ECHECS)


# Préfixes d'erreur produits par `executer` ci-dessous. Ils vivent ICI, avec le code qui
# les émet, et non chez l'appelant : `assistant._est_erreur_outil` les importait en double,
# et deux listes qui doivent rester synchrones finissent toujours par diverger.
PREFIXES_ERREUR = (
    "Impossible :", "Échec (", "Indisponible (", "Brique injoignable (",
    "Erreur (", "Outil inconnu :",
)


def est_erreur(resultat: str) -> bool:
    """Vrai si `executer` a renvoyé un message d'erreur.

    Trois formes, toutes réellement émises quelque part dans le Cœur :
    - une chaîne préfixée (cf. `PREFIXES_ERREUR`) ;
    - un JSON portant un champ `erreur` truthy (blocages guardrail S221 / gate S222) ;
    - un JSON portant ``"ok": false`` — la forme que produit le dispatch DYNAMIQUE des
      capacités de manifeste (`outils_communs._appel_dynamique` : brique qui refuse,
      202 sans job_id, poll en erreur, délai dépassé) ainsi que `_forge_appel`. Cette
      forme n'a AUCUN champ `erreur`, donc elle passait pour un succès (revue finale
      S228, Finding C3) : un `forge_entretien_demarrer` en échec activait le routage
      structurel d'entretien et confisquait le fil ; côté guardrail, les pannes HTTP
      des capacités dynamiques n'incrémentaient aucun compteur d'échec.

    ``"ok": false`` seulement — ``ok`` absent n'est jamais une erreur (une réponse
    métier normale n'a pas à porter ce champ).
    """
    resultat = resultat or ""
    if resultat.startswith(PREFIXES_ERREUR):
        return True
    try:
        data = json.loads(resultat)
        return bool(data.get("erreur")) or data.get("ok") is False
    except Exception:  # noqa: BLE001 — résultat non JSON : ce n'est pas une erreur
        return False


async def _notifier_approbation(registre, demande: dict) -> None:
    await approbations_canal.notifier(registre, demande)


def est_sensible(nom: str, registre) -> str | None:
    """Niveau de sensibilité (`reversible|donnees|destructif`) d'une capacité de manifeste,
    ou None (lecture, champ absent, outil inconnu). S245.

    FAIL CLOSED : la valeur est normalisée (`str().strip().lower()`). Absente/None/`lecture`
    -> None (non gardée) ; un niveau connu -> ce niveau ; TOUTE autre valeur (faute de frappe,
    `True`, ...) -> `destructif` (le plus strict) avec un avertissement dans les logs."""
    cap = _capacites_dynamiques(registre).get(nom)
    brut = (cap or {}).get("sensibilite")
    if brut is None:
        return None
    valeur = str(brut).strip().lower()
    if valeur == "lecture":
        return None
    if valeur in approbations.NIVEAUX_SENSIBLES:
        return valeur
    logging.getLogger(__name__).warning(
        "capacité %r : sensibilite invalide %r -> traitée comme 'destructif' (fail closed)",
        nom, brut)
    return "destructif"


def niveau_requis(nom: str, registre, en_entreprise: bool | None = None) -> str | None:
    """Le niveau du bouton qui garde `nom`. S289 — en entreprise, toute action en a un : un
    « oui » écrit, le modèle le prenait pour un bouton."""
    if en_entreprise is None:
        en_entreprise = bool(entreprises.ACTIVE.get())
    return est_sensible(nom, registre) or (
        "reversible" if en_entreprise and est_action(nom, registre) else None)


def est_prerequis(nom: str, registre) -> tuple[str, ...]:
    """Prérequis déclarés par le manifeste d'une capacité gardée (S247). Une valeur qui n'est ni
    une liste ni un texte est ignorée : la garde `sensibilite` reste seule en vigueur."""
    brut = (_capacites_dynamiques(registre).get(nom) or {}).get("prerequis")
    if isinstance(brut, str):
        brut = [brut]
    if not isinstance(brut, list):
        return ()
    return tuple(str(p).strip() for p in brut if str(p).strip())


def _id_app(d: dict) -> str | None:
    v = d.get("app_id")
    return v.strip() if isinstance(v, str) and v.strip() else None


async def _enregistrer_preuve_eventuelle(nom: str, args: dict, resultat: str, registre) -> None:
    """Si `nom` déclare `fournit_preuve`, lit le verdict DANS le résultat de la brique (jamais
    dans les arguments), enregistre la preuve et renotifie les demandes libérées."""
    preuve = (_capacites_dynamiques(registre).get(nom) or {}).get("fournit_preuve")
    if not preuve or est_erreur(resultat):
        return
    try:
        d = json.loads(resultat)
        if d.get("ok") is not True or d.get("verdict") not in ("valide", "invalide"):
            return
        pid = d.get("preuve_id")
        if str(preuve) in approbations.PREUVES_PAR_CIBLE:
            # Preuve par cible : la clé vient des ARGUMENTS exécutés ; `app`/`app_id` du résultat
            # sont ignorés (un verdict ne peut pas élargir la portée de la preuve). L'app_id EST
            # la clé composite : sinon l'alias ferait partager une seule preuve à tous les users.
            cle = approbations.cle_preuve(str(preuve), args)
            if cle is None:
                return
            cles, app_id = [cle], cle
        else:
            cles = [(args or {}).get("app"), d.get("app"), d.get("app_id")]
            app_id = _id_app(d)
        if d.get("verdict") == "invalide":
            # La dernière vérification fait foi : un verdict invalide annule toute preuve valide.
            if isinstance(pid, str) and pid.strip():
                approbations.revoquer_preuve(str(preuve), [k for k in cles if k],
                                             app_id=app_id)
            return
        expire_a = d["expire_a"]
        if (not isinstance(pid, str) or not pid.strip() or isinstance(expire_a, bool)
                or not isinstance(expire_a, (int, float)) or not math.isfinite(expire_a)):
            return
        libres = approbations.enregistrer_preuve(
            str(preuve), [k for k in cles if k], pid, float(expire_a), app_id=app_id)
    except Exception as exc:  # noqa: BLE001 — fail closed : aucune preuve, résultat inchangé
        if not isinstance(exc, (ValueError, KeyError, TypeError, AttributeError)):
            logging.getLogger(__name__).warning("enregistrement de preuve en échec : %s", exc)
        return
    for id_ in libres:
        try:
            await _notifier_approbation(registre, approbations.lire(id_))
        except Exception as exc:  # noqa: BLE001 — ne doit jamais altérer le résultat
            logging.getLogger(__name__).warning("renotification d'approbation en échec : %s", exc)


# Le résumé est stocké en base, envoyé sur Telegram et répété dans l'édition finale : il ne doit
# JAMAIS contenir de secret. On masque donc la valeur des arguments dont le NOM évoque un secret,
# les mots de passe intégrés à une URL (scheme://user:mdp@hôte) et les jetons opaques longs.
# L'empreinte qui lie l'approbation est calculée ailleurs, sur les VRAIS arguments : cette
# expurgation ne change que l'affichage.
_CLES_SECRETES = ("pass", "pwd", "secret", "token", "key", "auth", "credential", "dsn",
                  "cookie", "bearer")
_RE_URL_IDENTIFIANTS = re.compile(r"(\w[\w+.\-]*://[^\s:/@]+:)[^\s@/]+(@)")
_RE_JETON_OPAQUE = re.compile(r"[A-Za-z0-9_\-]{32,}")
_RE_QUERY_SECRET = re.compile(
    r"([?&](?:token|key|password|passwd|pwd|secret|sig|signature|auth|apikey|api_key|"
    r"access_token)=)[^&\s#'\"]+", re.IGNORECASE)
_RE_BEARER = re.compile(r"(\bBearer\s+)[^\s'\",;]+", re.IGNORECASE)
_VALEUR_MAX = 80
# S249c : un texte destiné à une personne extérieure doit être montré EN ENTIER à l'approbateur.
_CLES_TEXTE_INTEGRAL = frozenset({"texte"})
_VALEUR_TEXTE_MAX = 400
_RESUME_MAX = 700
_PROFONDEUR_MAX = 5


def _cle_secrete(cle) -> bool:
    return any(m in str(cle).lower() for m in _CLES_SECRETES)


def _expurger_texte(texte: str) -> str:
    texte = _RE_URL_IDENTIFIANTS.sub(r"\1***\2", texte)
    texte = _RE_QUERY_SECRET.sub(r"\1***", texte)
    texte = _RE_BEARER.sub(r"\1***", texte)
    return _RE_JETON_OPAQUE.sub("***", texte)


def _expurger(valeur, profondeur: int = 0):
    """Copie de `valeur` sans secret, récursivement (affichage seulement, jamais l'empreinte)."""
    if isinstance(valeur, str):
        return _expurger_texte(valeur)
    if isinstance(valeur, (dict, list, tuple, set, frozenset)) and profondeur >= _PROFONDEUR_MAX:
        return "…"
    if isinstance(valeur, dict):
        return {k: ("***" if _cle_secrete(k) else _expurger(v, profondeur + 1))
                for k, v in valeur.items()}
    if isinstance(valeur, (list, set, frozenset)):
        return [_expurger(v, profondeur + 1) for v in valeur]
    if isinstance(valeur, tuple):
        return tuple(_expurger(v, profondeur + 1) for v in valeur)
    if valeur is None or isinstance(valeur, (bool, int, float)):
        return valeur
    return _expurger_texte(repr(valeur))


def _valeur_affichable(cle: str, valeur) -> str:
    if _cle_secrete(cle):
        return "'***'"
    if cle in _CLES_TEXTE_INTEGRAL and isinstance(valeur, str):
        # S249c : texte destiné à une personne extérieure, montré TEL QU'ENVOYÉ (ni repr ni masquage :
        # l'approbateur doit lire exactement ce qui part) ; coupe visible au-delà de la limite.
        return f"«{valeur}»" if len(valeur) <= _VALEUR_TEXTE_MAX else f"«{valeur[:_VALEUR_TEXTE_MAX - 1]}…»"
    texte = repr(_expurger(valeur))
    maxi = _VALEUR_TEXTE_MAX if cle in _CLES_TEXTE_INTEGRAL else _VALEUR_MAX
    return texte if len(texte) <= maxi else texte[:maxi - 1] + "…"


def _resume_action(nom: str, args: dict) -> str:
    """Résumé lisible montré à l'humain : la capacité et ses arguments (secrets expurgés)."""
    utiles = {k: v for k, v in (args or {}).items() if k != "confirme" and v is not None}
    detail = ", ".join(f"{k}={_valeur_affichable(k, v)}"
                       for k, v in sorted(utiles.items())) or "sans argument"
    return f"{nom}({detail})"[:_RESUME_MAX]


async def _executer_garde(nom: str, args: dict, registre) -> str:
    """Droits, entreprise, approbation, puis exécution."""
    if est_reserve_admin(nom, registre) and not droits.ADMIN_CERVEAU.get():
        resultat = droits.refus(nom)
    else:
        active = entreprises.ACTIVE.get()
        if active:
            try:
                args = entreprises.cadrer(nom, args, registre)
                if args.get("pole_id") or nom in entreprises.SANS_POLE:
                    args = await entreprises.verifier_pole(
                        args, registre, libre=nom in entreprises.SANS_POLE)
                if nom == "agenda_consulter":  # filtré ici : la brique ne connaît pas l'entreprise
                    return await entreprises.agenda_consulter(registre, args.get("debut"), args.get("fin"))
                if nom == "entreprise_envoyer_pdf":
                    return await entreprises.envoyer_pdf(registre, str(args.get("document_id") or ""))
                if nom in entreprises.FICHIERS:
                    return await entreprises.outil_document(registre, nom, str(args.get("document_id") or ""))
                if nom in entreprises.AGENDA:
                    args = await entreprises.cadrer_agenda(nom, args, registre)
            except (ValueError, entreprises.Indisponible) as e:
                return f"Impossible : {e}"
        niveau = niveau_requis(nom, registre)
        id_appr = None
        if niveau:
            resume = _resume_action(nom, args)
            if active and args.get("pole_id") and entreprises.NOM_POLE.get():
                # L'identifiant est masqué dans le résumé : on montre le nom du pôle.
                resume = resume.replace(f"pole_id={_valeur_affichable('pole_id', args['pole_id'])}",
                                        f"pôle={entreprises.NOM_POLE.get()}")
            id_appr, refus, nouvelle = approbations.exiger(
                nom, {**args, "_entreprise": active} if active else args, niveau,
                f"[{active['nom']}] {resume}" if active else resume,
                prerequis=est_prerequis(nom, registre))
            if refus:
                if nouvelle:
                    try:
                        await _notifier_approbation(registre, nouvelle)
                    except Exception as exc:  # noqa: BLE001 — le refus doit toujours revenir
                        logging.getLogger(__name__).warning(
                            "notification d'approbation en échec (%s) : %s", nom, exc)
                return refus
            args = {**args, "confirme": True}   # l'approbation EST la confirmation
        try:
            resultat = await _executer(nom, args, registre)
        except BaseException as exc:
            if id_appr:
                approbations.conclure(id_appr, False, f"interrompue : {type(exc).__name__}")
            raise
        await _enregistrer_preuve_eventuelle(nom, args, resultat, registre)
        if id_appr:
            approbations.conclure(id_appr, not est_erreur(resultat), resultat)
            try:   # best-effort : message Telegram édité à l'état final (✅ Exécutée / ⚠️ Échec)
                await approbations_canal.mettre_a_jour(registre, approbations.lire(id_appr))
            except Exception as exc:  # noqa: BLE001 — ne doit jamais altérer le résultat
                logging.getLogger(__name__).warning(
                    "mise à jour finale d'approbation en échec (%s) : %s", nom, exc)
    active = entreprises.ACTIVE.get()
    if active and '"confirmation_requise": true' in resultat:  # la demande nomme l'entreprise
        donnees = json.loads(resultat)
        donnees["message"] = f"[{active['nom']}] {donnees.get('message', '')}"
        resultat = json.dumps(donnees, ensure_ascii=False)
    return resultat


async def executer(nom: str, args: dict, registre) -> str:
    """Exécute un outil et renvoie une chaîne (résultat ou message) pour le LLM.

    On ouvre un client HTTP partagé, puis on interroge chaque dispatcher de domaine
    dans l'ordre ; le premier qui reconnaît `nom` renvoie une chaîne. À défaut, on
    tente une capacité dynamique (découverte par manifest, S64). Le filet d'erreurs
    (try/except) reste ici, centralisé, inchangé.

    Point de passage UNIQUE du chat, du co-agent et de /mcp : c'est donc ici que les outils
    réservés à l'admin du cerveau sont refusés hors tour admin (revue S240, C-B, droits.py).

    S287 : dans une entreprise, seul ce qui est cloisonnable passe, avec son identifiant imposé.
    Une approbation retient l'entreprise (`_entreprise`) et la restaure à la reprise ; hors
    reprise, un `_entreprise` venu du modèle est jeté.

    S245 : une capacité qui déclare `sensibilite` ne s'exécute que si `approbations.exiger`
    consomme une approbation humaine de même empreinte — QUEL QUE SOIT l'appelant (chat,
    co-agent, MCP) : c'est ce qui ferme le trou signalé dans l'ADR du gate (S222)."""
    args = dict(args or {})
    memorisee = args.pop("_entreprise", None)
    jeton = None
    if memorisee and approbations.REPRISE.get():
        jeton = entreprises.ACTIVE.set(memorisee)
    try:
        resultat = await _executer_garde(nom, args, registre)
    finally:
        if jeton:
            entreprises.ACTIVE.reset(jeton)
    _APPELS[nom] = _APPELS.get(nom, 0) + 1
    if est_erreur(resultat):
        _ECHECS[nom] = _ECHECS.get(nom, 0) + 1
    return resultat


async def _executer(nom: str, args: dict, registre) -> str:
    # « qui » apparaît dans les messages d'erreur. Pour une capacité de manifeste on nomme la
    # BRIQUE puis l'outil : « Brique injoignable (video_resumer) » faisait croire à l'assistant
    # que `video_resumer` était une brique (incident Telegram 2026-11-24).
    qui = nom
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            for dispatch in _DISPATCHERS:
                res = await dispatch(nom, args, registre, client)
                if res is not None:
                    return res
            # — CAPACITÉS DYNAMIQUES (S64) : routées par le catalogue des manifests —
            cap = _capacites_dynamiques(registre).get(nom)
            if cap:
                qui = f"{cap['brique']} · outil {nom}"
                # Brique endormie (S243) : on la réveille AVANT l'appel. Une action pas encore
                # confirmée ne réveille rien : `_appel_dynamique` ne fera que demander l'accord.
                if not (cap.get("action") and not (args or {}).get("confirme")):
                    echec = await sommeil.assurer_eveillee(registre, cap["brique"])
                    if echec:
                        return echec
                return await _appel_dynamique(client, cap, args)
            return f"Outil inconnu : {nom}"
    except ValueError as e:
        return f"Impossible : {e}"
    except cycle_de_vie.EchecCycle as e:
        return f"Échec ({qui}) : {e}"
    except RuntimeError as e:  # brique absente du registre
        return f"Indisponible ({qui}) : {e}"
    except httpx.HTTPError as e:
        return f"Brique injoignable ({qui}) : {e}"
    except Exception as e:  # noqa: BLE001
        return f"Erreur ({qui}) : {e}"
