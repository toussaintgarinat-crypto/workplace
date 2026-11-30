# Brique jumeaux — jumeaux numériques géométriques (S251b)

Port **6260**. Construit le jumeau 3D d'une **zone de ville** à partir de données IGN ouvertes
(Licence Ouverte 2.0), le catalogue, le sert en GLB et l'affiche (viewer three.js, vendoré, zéro CDN).

## Ce que c'est — et ce que ce n'est pas
Jumeau **géométrique** : terrain (MNT LiDAR HD), bâtiments (emprises BD TOPO extrudées jusqu'au toit
mesuré par le MNS, 90e percentile ; repli hauteur BD TOPO puis 3 m), végétation (colonnes de 3 m là où
le MNS dépasse le sol de 2,5 m hors bâtiment). **Pas** de façades texturées, d'intérieurs ni de
classification LiDAR de la végétation. Données LiDAR de 2022-2023. Les jumeaux par vidéo
(Gaussian Splatting) sont une autre tranche (S252, bloquée par le GPU).

## API
| Méthode | Chemin | Rôle |
|---|---|---|
| `GET` | `/` | viewer (`?id=…`, `?api_key=…`) |
| `GET` | `/sante` | santé |
| `POST` | `/jumeaux/ville` | `{lieu` ou `latitude+longitude, rayon_m 50-500, nom?}` → **202** + id ; construction en tâche de fond |
| `GET` | `/jumeaux`, `/jumeaux/{id}` | catalogue / un jumeau (statut `en_cours` → `pret` ou `echec` + raison) |
| `GET` | `/jumeaux/{id}/modele.glb` | le modèle (Y haut, X est, −Z nord, mètres, origine = centre) |
| `DELETE` | `/jumeaux/{id}` | supprime catalogue + fichier |

Capacités de l'assistant : `jumeau_ville_creer` (action, `reversible`), `jumeaux_lister`, `jumeau_lire`,
`jumeau_supprimer` (action, `destructif`). Avant de créer, l'assistant appelle
`donnees_ouvertes_verifier` (brique geo, S251a).

## Honnêteté
Source IGN indisponible → statut `echec` avec la raison, jamais de modèle fictif. Un travail « en cours »
interrompu par un redémarrage devient `echec` au démarrage. Multi-tenant par empreinte de la clé API.

## Réglages
`JUMEAUX_DATA` (défaut `/data`), `JUMEAUX_MAX_EN_COURS` (défaut 2), `API_KEYS`, `CORS_ORIGINS` (via `.env` racine).

## Sources et licences
IGN LiDAR HD (MNS, MNT) et BD TOPO bâtiments — Licence Ouverte 2.0, attribution « © IGN » (portée dans le GLB
et la fiche). three.js r160 (MIT) vendoré dans `static/vendor/three/`.
