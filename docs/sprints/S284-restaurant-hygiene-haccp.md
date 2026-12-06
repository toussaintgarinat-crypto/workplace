# S284 — Module Hygiène (HACCP) du restaurant

Inspiré de Kooklin (logiciel HACCP sur tablette). **Outil de suivi et de preuve, pas une attestation de conformité** (responsabilité de l'exploitant ; avis qualifié requis pour s'en prévaloir lors d'un contrôle).

- **Températures** : appareils (frigo/congélateur/chaud) avec plage + fréquence ; relevé par l'équipe ; hors plage toujours enregistré + action corrective ; relevés en retard signalés.
- **Plan de nettoyage** : tâches quotidiennes/hebdo/mensuelles, cochées avec nom et heure.
- **Lots & DLC** : réception (saisie ou photo d'étiquette lue par OCR vision + LLM, **proposition à valider**, rien créé automatiquement), DLC après ouverture plafonnée à la DLC d'origine, étiquette imprimable, consommé/jeté.
- **Alertes** : e-mail au patron (brique mail) une fois par objet et par jour (relevé hors plage/en retard, DLC proche/périmée) ; résultat honnête (`non_configure` sans brique mail).
- **Dossier DDPP** : export CSV et page imprimable (PDF) de tout l'historique sur une période.
- **Droits** : l'équipe saisit (`/hygiene` ou 🧼 depuis la cuisine), le patron règle et exporte.
- **Hors périmètre** : capteurs connectés, imprimante d'étiquettes dédiée, certification.
