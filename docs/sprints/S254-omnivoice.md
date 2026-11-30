# S254 — OmniVoice, fournisseur de voix local (clonage)

Statut : **codé et testé hors modèle** (2026-11-30), branche `s251a-donnees-ouvertes`. Non poussé, non déployé.

## Ce qui est fait
- `briques/voix/fournisseurs.py` : classe `OmniVoice`, OPT-IN inerte (`VOIX_OMNIVOICE=1` + `pip install omnivoice` + PyTorch). Clone (`voix` ou `OMNIVOICE_REF_WAV`, `OMNIVOICE_REF_TEXT` optionnel), voix designée (`OMNIVOICE_INSTRUCT`), sinon voix automatique. Appareil `OMNIVOICE_DEVICE` (défaut `cpu` ; `cuda:0`, `mps`, `xpu`).
- Sortie WAV 16 bits 24 kHz assemblée en bibliothèque standard (pas de numpy/soundfile à embarquer), Ogg/Opus via ffmpeg pour Telegram.
- Enregistré dans le registre, l'ordre par défaut (après `coqui`), la page de réglage et l'énumération du manifeste.
- 4 tests (inertie, disponibilité, priorité des arguments, chaîne complète avec faux modèle). Filet `voix` vert.

## Licences (vérifiées sur le README et la fiche Hugging Face)
- Code : Apache-2.0.
- **Poids préentraînés : CC-BY-NC** (non commercial, données d'entraînement type Emilia).
- Tokenizer audio embarqué : licence communautaire Boson Higgs Audio 2 (dérivée Meta Llama 3).
- Conséquence : **même limite que Coqui XTTS**. OK pour un usage personnel ; ne remplace pas XTTS pour du commercial. (Une note antérieure disait le contraire : elle était fausse.)

## Non prouvé
- Aucune synthèse réelle : le modèle (~600 Mo) n'a pas été téléchargé ni exécuté ici. Qualité en français, vitesse CPU et clonage réel restent à mesurer.
- Le clonage de la brique (`clone:<nom>`, `moteur.py`) force toujours `coqui`. OmniVoice s'utilise par `voix` = chemin d'un WAV ou `OMNIVOICE_REF_WAV`, pas encore par la bibliothèque de clones.

## Pour essayer
`pip install torch torchaudio omnivoice` puis `VOIX_OMNIVOICE=1 VOIX_PROVIDERS=omnivoice,piper` ; sur un Mac Apple Silicon `OMNIVOICE_DEVICE=mps`.
