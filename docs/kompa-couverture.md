# Carte Kompa → briques Workplace

Source : `~/Downloads/kompa-map.json` (45 intentions, 7 branches). Objectif : que l'assistant fasse un maximum de choses via les briques.
Établi le 2026-11-30 à partir des **manifestes** (`briques/*/manifest.json`) : une capacité listée = un outil que le Cœur expose au modèle. **Ce n'est pas une preuve d'usage réel** : chaque ligne « oui » dit « un outil existe », pas « le résultat est bon ».

Légende : ✅ outil dédié · 🟡 partiel (outil proche, ou le modèle seul sans brique) · ❌ rien

## Créer
| Intention | État | Via |
|---|---|---|
| Écrire une histoire | ✅ | `studio_*` (44 outils : bible, épisodes, personnages) |
| Rédiger ses e-mails | ✅ | `mail_composer`, `mail_brouillon_repondre` |
| Article de blog | 🟡 | modèle seul (pas d'outil de publication) |
| Générer une illustration | ✅ | `image_generer`, `image_couverture` |
| Créer un logo | 🟡 | `image_generer` (pas de rendu vectoriel) |
| Retoucher une photo | ❌ | aucune capacité d'édition d'image (seulement génération) |
| Générer une vidéo | ✅ | `video_generer`, `video_teaser`, `video_carte_titre` |
| Présentateur virtuel | 🟡 | `video_animer` (animer une image), pas d'avatar parlant synchronisé |
| Créer une chanson | 🟡 | projet `~/Desktop/music-studio` (hors Workplace, pas encore une brique) : texte → partition jouable dans le navigateur, **pas** de chanson enregistrée avec voix |
| Maîtriser les paroles | 🟡 | modèle seul, sans moteur de musique derrière |
| Une voix off | ✅ | brique `voix` (piper, kokoro, openai, elevenlabs…) |
| Cloner sa voix | 🟡 | `voix_clones_*` existent, mais le moteur de clonage actuel (Coqui XTTS) est **non commercial** → piste OmniVoice |

## Réfléchir
| Intention | État | Via |
|---|---|---|
| Brainstormer (seul / faire critiquer) | 🟡 | modèle seul ; `memoire_*` pour garder les idées |
| Discuter avec ses docs | ✅ | `forge_rag_chercher`, `ingestion_*`, `vision_lire` |
| Recherche approfondie | ✅ | `recherche_web`, `page_lire`, `recherche_synthetiser` |
| Vérifier une info | 🟡 | `recherche_web` + modèle ; pas de procédure de vérification dédiée |
| Prendre une décision | 🟡 | modèle seul + `memoire_*` ; `audit_*` pour le cas entreprise |

## Automatiser
| Intention | État | Via |
|---|---|---|
| Trier sa boîte mail | ✅ | `mail_trier`, `mail_filtre_creer` |
| Brouillons de réponse | ✅ | `mail_brouillon_repondre` (envoi sur validation) |
| Extraire des données | ✅ | `ingestion_*`, `vision_lire`, `connecteurs_*` |
| Connecter ses applis | ✅ | `connecteurs_*` (PyAirbyte), `connexion_*` (messageries) |
| Compte-rendu automatique | ✅ | `transcription_depuis_url` + `transcription_resumer`, `video_resumer` |
| Préparer une réunion | 🟡 | `agenda_*` + `mail_*` + `memoire_*` : tous présents, mais aucune procédure qui les enchaîne |

## Apprendre
| Intention | État | Via |
|---|---|---|
| Pratiquer une langue | 🟡 | voix temps réel (`voix/realtime.py`) + modèle ; pas de suivi de progression |
| Comprendre un sujet / Réviser avec un tuteur | 🟡 | modèle + `memoire_*` ; pas de suivi de révision |
| Préparer un entretien | 🟡 | modèle seul |

## Coder
| Intention | État | Via |
|---|---|---|
| Créer un site web / une petite appli | ✅ | `generateur_app_generer`, `livraison_deployer` |
| Analyser des données | 🟡 | `ingestion_*` + `calcul_*` ; pas d'outil d'analyse tabulaire dédié |
| Se faire aider pour coder | ✅ | `dev_*` (auto-atelier sur les briques) |

## Se simplifier la vie
| Intention | État | Via |
|---|---|---|
| Cuisiner avec ce qu'on a | 🟡 | modèle seul (pas de photo de frigo → `vision_lire` à tester) |
| Planifier un voyage | 🟡 | `geo_*`, `recherche_web`, `agenda_*` ; pas de réservation |
| Courrier administratif | ✅ | `mail_composer`, `mail_demarchage_postal_*`, `export_pdf` |
| Un programme sportif | 🟡 | modèle seul + `agenda_*` |

## Ce que cette carte ne contient pas, et que Workplace a déjà
Jumeaux numériques (`jumeaux`, `geo_donnees_ouvertes_verifier`), paiements, téléphonie, restaurant, livraison/support, World Engine. Kompa est une carte d'usages grand public ; Workplace va plus loin côté métier.

## Décompte
Sur 36 intentions-feuilles : **16 ✅, 19 🟡, 1 ❌** (retouche photo).

## Trous qui valent un sprint (par rapport au coût)
1. **Chaîner des outils déjà là** (préparer une réunion, vérifier une info) : pas de nouvelle brique, une procédure dans le prompt du Cœur. Gain élevé, coût faible.
2. **Retouche d'image** : ajouter une capacité d'édition (inpainting / suppression d'arrière-plan) à `images` via un fournisseur. Coût moyen.
3. **Musique** : `music-studio` (AGPL-3.0, à toi) donne texte → partition ; en faire une brique ou la brancher à l'assistant reste à décider.
4. **Cloner sa voix proprement** : OmniVoice (voir `docs/sprints/S254-omnivoice.md`).

## Limites de ce tableau
- Un « 🟡 modèle seul » peut très bien marcher : le Cœur répond sans outil. Je ne l'ai pas mesuré.
- Je n'ai pas appelé chaque outil en conditions réelles. L'état réel du stack HP est inconnu (injoignable depuis 2026-11-28).
