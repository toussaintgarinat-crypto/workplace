# Brique `app-builder` (port 6320)

Sert **Strategic App Builder Studio** (page statique) depuis Workplace. Aucune logique, aucune donnée :
les projets restent dans le `localStorage` du navigateur. **Pas d'authentification propre → mesh uniquement.**

`index.html` et `questionnaire.json` sont des **copies** : source = dépôt `strategic-app-builder`.
Pour les mettre à jour : `scripts/publier-vers-workplace.sh` (là-bas), puis reconstruire l'image.

Tests : `python3 -m pytest briques/app-builder`.
