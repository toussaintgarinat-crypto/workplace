# S286 — Franchise en base de TVA et bascule guidée (Forge)

## Intention
Permettre à une micro-entreprise / EI de suivre son chiffre d'affaires face aux seuils de franchise,
d'être alertée à temps, et de passer à la TVA sans facture fausse. Premier usage : YourOwnPro
(début d'activité 2027-03-03, supposée en franchise tant que le SIE n'a pas répondu autre chose).

## Approches
- **A. Dans Forge, montants existants convertis en décimales exactes — retenue.** Blocage fiable au
  plus près de la facturation ; coût : migrer les factures en base (peu nombreuses aujourd'hui).
- B. Dans Forge sans toucher à l'existant : plus rapide, mais les anciens montants restent en
  flottants 4 octets (imprécis au centime au-delà d'environ 10 000 €).
- C. Brique séparée : Forge presque intact, mais blocage contournable et données dupliquées.

## Règles fiscales (BOFiP BOI-TVA-DECLA-40-10-10 et -40-10-20, versions du 2026-07-01)
| Nature | Seuil de base (année N-1) | Seuil majoré (année N) |
|---|---|---|
| Services | 37 500 € | 41 250 € |
| Ventes de biens, restauration sur place, hébergement | 85 000 € | 93 500 € |

- Les seuils dépendent de la **nature des opérations**, pas de BIC/BNC (le rattachement BIC/BNC/mixte
  est saisi et affiché, il ne change aucun calcul).
- Activité mixte : le total doit respecter 85 000 / 93 500 **et** la part services 37 500 / 41 250.
- Base dépassée en N (majoré respecté) : TVA à partir du 1er janvier N+1.
- Majoré dépassé : TVA **dès le jour du dépassement** (strictement supérieur au seuil).
- Année de création : seuils × jours d'activité / 365, du début d'activité au 31/12.
  Pour 2027 à partir du 03/03 (304 jours) : services 31 232,88 € / 34 356,16 €.
  Année de création : le majoré proratisé s'applique en cours d'année, la base proratisée
  décide de l'année suivante.
- Le CA retenu est le HT **dont la TVA serait exigible** : date d'encaissement pour les services,
  date de livraison pour les biens (acompte : date d'encaissement). La demande disait « encaissé » :
  c'est exact pour les services, pas pour les biens. On applique la règle officielle.
- Cessions d'immobilisations exclues.

Les seuils vivent dans un fichier de configuration versionné, par année d'effet
(`app/config/seuils_tva.json`), avec leur source. Une année sans entrée reprend la dernière connue,
et l'écran le signale « seuils à vérifier ».

## Périmètre du calcul
Les seuils sont ceux de l'**entreprise**, pas de la structure Forge : on additionne toutes les
structures visibles de l'utilisateur qui portent le même SIREN (9 premiers chiffres du SIRET).
Réglages (début d'activité, nature, rattachement, statut) : un par SIREN.

## Évolution de l'entreprise
La franchise de TVA n'est pas propre à la micro : le module sert aussi en EI au réel et en société.
- Le réglage porte une **forme** : `micro`, `ei_reel`, `societe` (informative, aucun calcul n'en dépend).
- Micro → EI au réel : même SIREN ; on change la forme, avec sa date, journalisée.
- Passage en société : nouveau SIREN, donc nouvelle structure Forge et nouveau réglage (son propre
  début d'activité). L'ancienne structure et son historique restent consultables, rien n'est déplacé.
- **L'identité de l'émetteur est figée sur chaque facture validée** (toute structure, module actif
  ou non) : modifier la fiche ne réécrit jamais une facture déjà émise.
Hors périmètre : démarches de transformation, reprise des seuils ou des contrats entre deux SIREN
(à vérifier avec un comptable le moment venu), comptabilité au réel.

## États
| État | Sens | Effet |
|---|---|---|
| `FRANCHISE_BASE` | sous 80 % | factures sans TVA, mention 293 B |
| `ALERTE_SEUIL` | ≥ 80 % de la base | idem, avec bandeau |
| `TRANSITION_MANUELLE` | la TVA est due (ou option en cours) mais pas encore confirmée | **validation d'une facture sans TVA refusée** |
| `ASSUJETTI_TVA` | confirmé avec date d'effet | TVA calculée, numéro exigé, mention 293 B retirée |

`ALERTE_SEUIL` et le passage en `TRANSITION_MANUELLE` sont calculés. Seul l'utilisateur
met en `ASSUJETTI_TVA`. L'option volontaire suit le même chemin, sans condition de seuil.
Le choix du régime suit la **date du fait générateur** : une prestation réalisée avant le jour du
dépassement (ou avant la date d'effet) reste sans TVA, même facturée ou payée après. La facture porte
donc une « date de prestation / livraison » (défaut : date d'émission).

## Validation et mentions
« Valider » = sortir une **facture** du brouillon, par tous les chemins : modification du statut,
envoi par e-mail, action de l'assistant, transformation suivie d'un envoi. La règle est écrite une
fois et appelée partout. À la validation, le régime et la mention sont **figés sur la facture** :
un PDF réédité après la bascule ne change pas. La mention ne vient plus du texte libre de la fiche
émetteur quand le module est activé pour ce SIREN. Devis : même gabarit selon l'état courant, sans blocage.
Une facture validée n'est plus modifiable sur ses lignes et montants (aujourd'hui elle l'est).
Une structure sans module activé garde le comportement actuel.

## Garde-fou administratif
Écran de bascule : checklist (option ou seuil franchi, numéro de TVA demandé au SIE via
impots.gouv.fr, numéro reçu, date d'effet vérifiée, factures à rectifier relues), saisie du numéro
(`FR` + 2 caractères + 9 chiffres, cohérent avec le SIREN) et de la date d'effet, case de
confirmation explicite. Forge ne contacte aucune administration et ne vérifie pas le numéro en ligne.
En cas de dépassement du majoré, l'écran liste les factures datées à partir de ce jour émises sans
TVA : la rectification reste manuelle.

## Encaissements
Table `encaissements` : facture (facultative), date, montant TTC, moyen, note. Plusieurs par facture.
- Total encaissé = TTC → facture `payée` ; partiel → reste `envoyée` avec le reste dû affiché.
  Les relances portent sur le reste dû.
- Le HT d'un encaissement partiel = montant × HT / TTC, le dernier solde l'écart d'arrondi.
- Marquer `payée` (écran ou assistant) crée l'encaissement du solde à la date donnée.
- Recette sans facture Forge (saisie manuelle, datée) : couvre les ventes faites ailleurs et le
  chiffre de l'année précédente.
- Brouillons et factures non payées exclus. Suppression d'un encaissement : journalisée.

## Montants
Colonnes `total_ht/tva/ttc`, `tva_taux` : `REAL` → `NUMERIC`. Calculs en `Decimal`, arrondi au
demi supérieur, TVA arrondie par taux. La migration **recalcule** les totaux depuis les lignes
et liste tout écart avec l'ancien total au lieu de le corriger en silence pour une facture déjà
validée. L'API continue de renvoyer des nombres. Migration idempotente dans `scripts/init_db.py`
(pas d'Alembic), précédée d'une sauvegarde. Factures déjà `payée` : un encaissement du TTC à
`date_paiement` ; sans date, elle est listée « à compléter » et non comptée.

## Audit et réversibilité
Table `tva_journal`, ajout seul (aucune route de modification ni de suppression) : date, auteur,
SIREN, évènement (seuil franchi, changement de statut, changement de réglage ou de configuration de
seuils, encaissement supprimé), ancien état, nouvel état, cumul du moment. Chaque alerte n'est
journalisée et notifiée qu'une fois par année et par seuil.
Retour `ASSUJETTI_TVA` → franchise : possible avec confirmation tant qu'aucune facture avec TVA n'a été
validée ; ensuite refusé, avec renvoi vers le SIE.

## Simulation
Un aperçu sans écriture : « si j'encaisse X à telle date » ou « cette facture » → cumul, seuils,
état résultant, facture avec et sans TVA.

## Ce que l'utilisateur voit
En haut de Facturation :
```
TVA · Franchise en base            2027 (304 j)
Services  25 400 € / 31 232,88 €   ████████░░  81 %  ⚠
Majoré    34 356,16 €                 [Simuler] [Passer à la TVA]
```
Alertes à 80, 90, 100 % de la base et au franchissement du majoré : bandeau, plus un e-mail au
propriétaire. Une facture brouillon qui ferait franchir un seuil une fois payée est signalée.
Assistant : lire le suivi, simuler, ajouter un encaissement. **Pas** de bascule par l'assistant.

## Tests (unitaires, sur fonctions pures autant que possible)
Encaissements partiels et arrondi du solde ; changement d'année civile ; prorata de création ;
activité mixte ; biens (date de livraison) contre services (date d'encaissement) ; base contre
majoré, égalité exacte au seuil ; prestation antérieure au dépassement ; blocage sans numéro de TVA
sur chaque chemin de validation ; mention figée après bascule ; journal (contenu, unicité des
alertes, ajout seul) ; retour arrière refusé ; migration rejouée deux fois.

## Non-objectifs
Échéances URSSAF / TVA / CFE (sprint suivant, qui lira cet état) ; déclaration de TVA ; factures
rectificatives automatiques ; franchise UE (293 B bis) ; plafonds avocats / auteurs ; activités
saisonnières ; facturation électronique ; plafonds du régime micro (distincts de la TVA).

## À vérifier avant mise en service
- Statut réel auprès du SIE (le dossier indique la franchise ; l'utilisateur s'est dit assujetti).
- Les seuils d'ici 2027 : la loi de finances peut les changer.

## Laissé à l'implémenteur
Découpage des fichiers, noms des routes, forme exacte des écrans, stockage des réglages par SIREN.

## Choix faits sans l'utilisateur (à contester)
Cumul par SIREN ; recettes hors facture ; verrouillage des factures validées ; alertes par e-mail ;
assistant sans droit de bascule ; règle « livraison » pour les biens.
