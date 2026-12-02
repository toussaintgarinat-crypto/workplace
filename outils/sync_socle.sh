#!/usr/bin/env bash
# Synchronise les ASSETS FRONT PARTAGÉS dans chaque brique qui les sert.
#
# Pourquoi des copies ? Chaque brique est une image Docker autonome (build
# context = son propre dossier, `COPY . .`). Un fichier hors contexte n'entre
# pas dans l'image. Les SOURCES UNIQUES restent dans shared/ ; on en pousse une
# copie (en lecture seule conceptuellement) dans chaque brique consommatrice.
# Relancer ce script après toute édition d'une source.
#
#  • shared/manipulation_directe.js  (socle S101 : menu/modale/cliquer-déposer)
#  • shared/static/workplace.css     (design system S123 : tokens partagés)
set -euo pipefail
cd "$(dirname "$0")/.."

SOCLE="shared/manipulation_directe.js"
CSS="shared/static/workplace.css"

# Consommateurs du socle JS (dashboards riches : menu contextuel + drag).
SOCLE_BRIQUES=(studio personnages restaurant)
# Consommateurs du design system CSS (briques servant un front.html autoporté).
CSS_BRIQUES=(synopsis voix personnages studio transcription atelier-veille atelier-images-video)
# Consommateurs de la bibliothèque du contrat de données (S248) — stdlib pure.
CONTRAT_BRIQUES=(studio livraison)
# Consommateurs du masquage des secrets (S249a) — stdlib pure.
MASQUE_BRIQUES=(livraison support courrier-recommande signature)

n=0
for b in "${SOCLE_BRIQUES[@]}"; do
  cp "$SOCLE" "briques/$b/manipulation_directe.js"
  echo "→ briques/$b/manipulation_directe.js"; n=$((n+1))
done
# Le Cœur sert aussi le socle (dashboard) ; contexte de build = core/.
cp "$SOCLE" "core/manipulation_directe.js"
echo "→ core/manipulation_directe.js"; n=$((n+1))

for b in "${CSS_BRIQUES[@]}"; do
  cp "$CSS" "briques/$b/workplace.css"
  echo "→ briques/$b/workplace.css"; n=$((n+1))
done
# Le Cœur sert aussi le design system (dashboard) ; contexte de build = core/.
cp "$CSS" "core/workplace.css"
echo "→ core/workplace.css"; n=$((n+1))

for b in "${CONTRAT_BRIQUES[@]}"; do
  cp "shared/contrat_donnees.py" "briques/$b/contrat_donnees.py"
  echo "→ briques/$b/contrat_donnees.py"; n=$((n+1))
done

for b in "${MASQUE_BRIQUES[@]}"; do
  cp "shared/masque.py" "briques/$b/masque.py"
  echo "→ briques/$b/masque.py"; n=$((n+1))
done
echo "Assets front synchronisés dans $n cible(s)."
