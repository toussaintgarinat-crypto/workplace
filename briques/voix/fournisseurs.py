"""Fournisseurs de SYNTHÈSE VOCALE (TTS) — registre PROVIDER-AGNOSTIQUE (miroir transcription).

Un texte peut être vocalisé par plusieurs moteurs, essayés dans un ORDRE de préférence
configurable (`VOIX_PROVIDERS`). Chaque fournisseur expose la même interface minimale :

    nom            : identifiant court (clé du registre, valeur de `backend`) ;
    disponible()   : la config est-elle là (binaire/modèle/clé) ? — sync, SANS réseau ;
    async synthetiser(texte, voix, langue, format) -> (octets_audio, format) | LÈVE

Comme la transcription, la synthèse a un moteur SOUVERAIN local : **Piper** (TTS neuronal
rapide, CPU). Donc `piper` est le DÉFAUT, en tête de l'ordre — le texte ne sort pas de la
maison. Les fournisseurs hébergés (OpenAI, ElevenLabs, la Gateway) ne sont qu'un repli
OPT-IN pour qui les configure. Sans rien, le moteur (moteur.py) rend un repli HONNÊTE qui
le DIT (audio absent, `place_holder: true`) — jamais d'audio inventé, jamais de fausse voix.

Aucune clé n'est embarquée : tout se configure par variables d'env (cf. docker-compose.yml).
Piper a besoin d'un modèle de voix (`PIPER_VOICE` = chemin d'un .onnx) — sans lui, le moteur
souverain est simplement « non disponible » et on retombe sur le suivant, puis le placeholder.
"""
import asyncio
import os
import shutil
import subprocess
import tempfile
from typing import Optional

import httpx

_FMT_OPUS = {"opus", "ogg", "oga"}


def _vers_opus(wav: bytes) -> Optional[bytes]:
    """WAV → Ogg/Opus via ffmpeg (pour la bulle vocale Telegram `sendVoice`).

    Renvoie les octets Ogg/Opus, ou None si ffmpeg est absent / échoue (repli HONNÊTE :
    l'appelant garde alors le WAV, envoyé en fichier audio plutôt qu'en bulle vocale)."""
    binaire = os.getenv("FFMPEG_BIN", "ffmpeg")
    if not shutil.which(binaire):
        return None
    try:
        p = subprocess.run(
            [binaire, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-c:a", "libopus", "-f", "ogg", "pipe:1"],
            input=wav, capture_output=True, timeout=int(os.getenv("FFMPEG_TIMEOUT_S", "60")))
        return p.stdout if (p.returncode == 0 and p.stdout) else None
    except Exception:  # noqa: BLE001 — ffmpeg KO → repli honnête (on garde le WAV)
        return None


# ── Moteur SOUVERAIN local : Piper ──────────────────────────────
class Piper:
    """Piper TTS en local (binaire `piper`, installé via `piper-tts`). SOUVERAIN : le texte
    ne quitte pas la machine. On pilote le binaire en sous-processus (interface stable, à
    l'abri des changements d'API Python), sortie WAV. La voix est un modèle .onnx désigné
    par `PIPER_VOICE` (téléchargé une fois) ; sans modèle, le moteur est « non disponible »."""
    nom = "piper"

    def _bin(self) -> str:
        return os.getenv("PIPER_BIN", "piper")

    def _voix(self, voix: Optional[str] = None) -> Optional[str]:
        return voix or os.getenv("PIPER_VOICE") or None

    def disponible(self) -> bool:
        # Désactivable par env (tests déterministes / opt-out). Sinon : présent ssi le binaire
        # piper est dans le PATH ET un modèle de voix est configuré. Aucun réseau ici.
        if os.getenv("VOIX_LOCAL", "1") in ("0", "", "false", "no"):
            return False
        return bool(self._voix()) and shutil.which(self._bin()) is not None

    async def synthetiser(self, texte, voix, langue, format) -> tuple[bytes, str]:
        # Piper est synchrone → on le sort de la boucle asyncio.
        cible = (format or os.getenv("VOIX_FORMAT", "opus") or "").lower()
        return await asyncio.to_thread(self._bloquant, texte, voix, cible)

    def _bloquant(self, texte: str, voix: Optional[str], cible: str) -> tuple[bytes, str]:
        modele = self._voix(voix)
        if not modele or not os.path.exists(modele):
            raise RuntimeError("Modèle Piper introuvable (PIPER_VOICE).")
        chemin = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
        try:
            p = subprocess.run(
                [self._bin(), "--model", modele, "--output_file", chemin],
                input=texte.encode("utf-8"), capture_output=True,
                timeout=int(os.getenv("PIPER_TIMEOUT_S", "120")))
            if p.returncode != 0:
                raise RuntimeError("Piper a échoué : "
                                   + p.stderr.decode("utf-8", "ignore")[:160])
            with open(chemin, "rb") as f:
                audio = f.read()
        finally:
            try:
                os.unlink(chemin)
            except OSError:
                pass
        if not audio:
            raise RuntimeError("Piper n'a produit aucun audio.")
        # Piper sort du WAV ; pour une bulle vocale Telegram on convertit en Ogg/Opus.
        # Repli HONNÊTE : si ffmpeg manque, on garde le WAV (envoyé en fichier audio).
        if cible in _FMT_OPUS:
            opus = _vers_opus(audio)
            if opus:
                return opus, "ogg"
        return audio, "wav"


# ── Base HTTP pour les fournisseurs hébergés ────────────────────
class _HTTP:
    nom = ""
    timeout = 120

    def disponible(self) -> bool:
        raise NotImplementedError

    async def synthetiser(self, texte, voix, langue, format) -> tuple[bytes, str]:
        raise NotImplementedError


class OpenAI(_HTTP):
    """OpenAI /v1/audio/speech (tts-1 / tts-1-hd). Formats : opus (idéal message vocal Telegram),
    mp3, aac, flac, wav, pcm. Voix par défaut paramétrable (OPENAI_TTS_VOICE)."""
    nom = "openai"

    def disponible(self):
        return bool(os.getenv("OPENAI_API_KEY"))

    def _base(self):
        return os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")

    async def synthetiser(self, texte, voix, langue, format):
        fmt = format or os.getenv("VOIX_FORMAT", "opus")
        body = {"model": os.getenv("OPENAI_TTS_MODEL", "tts-1"), "input": texte,
                "voice": voix or os.getenv("OPENAI_TTS_VOICE", "alloy"),
                "response_format": fmt}
        async with httpx.AsyncClient(timeout=self.timeout) as c:
            r = await c.post(f"{self._base()}/audio/speech",
                             headers={"Authorization": f"Bearer {os.getenv('OPENAI_API_KEY')}"},
                             json=body)
            r.raise_for_status()
            return r.content, fmt


class ElevenLabs(_HTTP):
    """ElevenLabs text-to-speech. Voix multilingue de qualité. Sortie mp3 par défaut
    (output_format paramétrable). `ELEVENLABS_VOICE_ID` choisit la voix, `ELEVENLABS_MODEL`
    le modèle (eleven_multilingual_v2 par défaut)."""
    nom = "elevenlabs"

    def disponible(self):
        return bool(os.getenv("ELEVENLABS_API_KEY"))

    async def synthetiser(self, texte, voix, langue, format):
        voix_id = voix or os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
        sortie = os.getenv("ELEVENLABS_FORMAT", "mp3_44100_128")
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voix_id}"
        body = {"text": texte, "model_id": os.getenv("ELEVENLABS_MODEL",
                                                      "eleven_multilingual_v2")}
        async with httpx.AsyncClient(timeout=self.timeout) as c:
            r = await c.post(url, params={"output_format": sortie},
                             headers={"xi-api-key": os.getenv("ELEVENLABS_API_KEY")}, json=body)
            r.raise_for_status()
            # output_format "opus_48000_..." → conteneur ogg ; sinon mp3.
            return r.content, ("opus" if sortie.startswith("opus") else "mp3")


class Gateway(_HTTP):
    """Passe par la GATEWAY Workplace (proxy OpenAI-compatible /audio/speech). AUCUNE clé
    propre : réutilise la clé posée côté Gateway. Honnête : si la Gateway ne route pas le
    TTS, l'appel échoue et on retombe sur le fournisseur suivant (jamais de fausse voix)."""
    nom = "gateway"

    def disponible(self):
        return bool(os.getenv("GATEWAY_KEY"))

    def _url(self):
        return os.getenv("GATEWAY_URL", "http://host.docker.internal:4001").rstrip("/")

    async def synthetiser(self, texte, voix, langue, format):
        fmt = format or os.getenv("VOIX_FORMAT", "opus")
        body = {"model": os.getenv("VOIX_GATEWAY_MODEL", "tts-1"), "input": texte,
                "voice": voix or os.getenv("VOIX_GATEWAY_VOICE", "alloy"),
                "response_format": fmt}
        async with httpx.AsyncClient(timeout=self.timeout) as c:
            r = await c.post(f"{self._url()}/v1/audio/speech",
                             headers={"Authorization": f"Bearer {os.getenv('GATEWAY_KEY')}"},
                             json=body)
            r.raise_for_status()
            return r.content, fmt


# ── Moteurs LOCAUX NATURELS (souverains, OPT-IN inerte) ─────────
# Piper est rapide et souverain mais sonne « synthétique ». Ces moteurs rendent une voix
# bien plus NATURELLE, tout en restant LOCAUX (rien ne sort de la maison) — au prix d'une
# exécution plus LOURDE (gros modèles, idéalement un GPU). Ils sont donc INERTES par défaut :
#   • la dépendance Python n'est PAS dans requirements.txt (cf. requirements-voix-naturelle.txt),
#     elle est importée PARESSEUSEMENT (l'image et le build d'aujourd'hui ne changent pas) ;
#   • `disponible()` exige un DRAPEAU d'env explicite ET que la lib soit importable.
# Activation le jour où la machine encaisse : installer la dépendance, poser le drapeau, et
# mettre le moteur en TÊTE de l'ordre (`VOIX_PROVIDERS=kokoro,piper` — piper reste le repli).

def _drapeau(nom_env: str) -> bool:
    return os.getenv(nom_env, "0").strip().lower() in ("1", "true", "oui", "on", "yes")


class Kokoro:
    """Kokoro TTS en local (modèle ~82M, licence Apache, très naturel pour sa taille).

    OPT-IN : `VOIX_KOKORO=1` + `pip install kokoro soundfile`. Voix FR via `KOKORO_VOICE`
    (défaut `ff_siwis`) et `KOKORO_LANG` (défaut `f` = français). Le pipeline (chargement du
    modèle) est COÛTEUX → mis en cache sur l'instance (singleton du registre)."""
    nom = "kokoro"

    def __init__(self):
        self._pipe = None                         # pipeline Kokoro mis en cache (paresseux)

    def disponible(self) -> bool:
        if not _drapeau("VOIX_KOKORO"):
            return False
        try:
            import kokoro  # noqa: F401 — import paresseux : présent ssi installé
        except Exception:  # noqa: BLE001 — lib absente/cassée → moteur non disponible (honnête)
            return False
        return True

    async def synthetiser(self, texte, voix, langue, format) -> tuple[bytes, str]:
        cible = (format or os.getenv("VOIX_FORMAT", "opus") or "").lower()
        return await asyncio.to_thread(self._bloquant, texte, voix, cible)

    def _bloquant(self, texte: str, voix: Optional[str], cible: str) -> tuple[bytes, str]:
        import io

        import numpy as np
        import soundfile as sf
        from kokoro import KPipeline
        if self._pipe is None:
            self._pipe = KPipeline(lang_code=os.getenv("KOKORO_LANG", "f"))
        nom_voix = voix or os.getenv("KOKORO_VOICE", "ff_siwis")
        vitesse = float(os.getenv("KOKORO_SPEED", "1"))
        morceaux = [audio for _gs, _ps, audio in self._pipe(texte, voice=nom_voix, speed=vitesse)]
        if not morceaux:
            raise RuntimeError("Kokoro n'a produit aucun audio.")
        samples = np.concatenate(morceaux) if len(morceaux) > 1 else morceaux[0]
        buf = io.BytesIO()
        sf.write(buf, samples, 24000, format="WAV")     # Kokoro sort en 24 kHz
        wav = buf.getvalue()
        if cible in _FMT_OPUS:                            # bulle vocale Telegram
            opus = _vers_opus(wav)
            if opus:
                return opus, "ogg"
        return wav, "wav"


# Locuteur intégré XTTS-v2 retenu par défaut (« out of the box ») : le modèle multi-dataset
# embarque des voix studio nommées → XTTS marche SANS fichier de référence à fournir. Voix
# féminine neutre, multilingue (lit le français). Surchargé par COQUI_SPEAKER (intégré) ou,
# mieux, COQUI_SPEAKER_WAV (clone un timbre — c'est le point d'entrée du clonage S107).
_COQUI_SPEAKER_DEFAUT = "Ana Florence"


class Coqui:
    """Coqui XTTS-v2 en local (multilingue, CLONAGE de voix à partir d'un échantillon).

    OPT-IN : `VOIX_COQUI=1` + `pip install coqui-tts`. Modèle via `COQUI_MODEL` (défaut
    XTTS-v2), langue `COQUI_LANG` (défaut `fr`). XTTS a besoin d'une VOIX de référence ;
    par ordre de priorité : un fichier WAV (`COQUI_SPEAKER_WAV` — clone ce timbre), un
    locuteur intégré (`COQUI_SPEAKER`), sinon un locuteur intégré PAR DÉFAUT (marche « out
    of the box », cf. `COQUI_SPEAKER_DEFAUT`). GPU conseillé : `COQUI_DEVICE=cuda` (sinon
    CPU, lent — acceptable pour la voix de LECTURE). Modèle mis en cache sur l'instance.

    ⚠ Licence du modèle XTTS-v2 = CPML (non commerciale) : usage perso OK, à vérifier pour
    un usage commercial. Le DIRE honnêtement dans l'UI/README."""
    nom = "coqui"

    def __init__(self):
        self._tts = None                          # objet TTS mis en cache (paresseux)

    def disponible(self) -> bool:
        if not _drapeau("VOIX_COQUI"):
            return False
        try:
            import TTS  # noqa: F401 — import paresseux : présent ssi installé
        except Exception:  # noqa: BLE001 — lib absente/cassée → non disponible (honnête)
            return False
        return True

    @staticmethod
    def _args(texte, voix, langue) -> dict:
        """Construit les arguments de synthèse XTTS (PUR, sans importer TTS → testable).

        Priorité de la voix : `voix` ou `COQUI_SPEAKER_WAV` (clone un timbre) > `COQUI_SPEAKER`
        (locuteur intégré) > locuteur intégré PAR DÉFAUT (`COQUI_SPEAKER_DEFAUT`). On garantit
        toujours une voix → XTTS marche out-of-the-box, jamais d'erreur « voix manquante »."""
        kwargs = {"text": texte, "language": langue or os.getenv("COQUI_LANG", "fr")}
        ref = voix or os.getenv("COQUI_SPEAKER_WAV")
        if ref:
            kwargs["speaker_wav"] = ref
        else:
            kwargs["speaker"] = os.getenv("COQUI_SPEAKER") or os.getenv(
                "COQUI_SPEAKER_DEFAUT", _COQUI_SPEAKER_DEFAUT)
        return kwargs

    async def synthetiser(self, texte, voix, langue, format) -> tuple[bytes, str]:
        cible = (format or os.getenv("VOIX_FORMAT", "opus") or "").lower()
        return await asyncio.to_thread(self._bloquant, texte, voix, langue, cible)

    def _bloquant(self, texte, voix, langue, cible) -> tuple[bytes, str]:
        from TTS.api import TTS
        if self._tts is None:
            modele = os.getenv("COQUI_MODEL", "tts_models/multilingual/multi-dataset/xtts_v2")
            self._tts = TTS(modele)
            if os.getenv("COQUI_DEVICE"):
                self._tts.to(os.getenv("COQUI_DEVICE"))
        kwargs = self._args(texte, voix, langue)
        chemin = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
        try:
            self._tts.tts_to_file(file_path=chemin, **kwargs)
            with open(chemin, "rb") as f:
                wav = f.read()
        finally:
            try:
                os.unlink(chemin)
            except OSError:
                pass
        if not wav:
            raise RuntimeError("Coqui n'a produit aucun audio.")
        if cible in _FMT_OPUS:
            opus = _vers_opus(wav)
            if opus:
                return opus, "ogg"
        return wav, "wav"


def _wav_pcm16(morceaux, cadence: int) -> bytes:
    """Assemble des morceaux de flottants [-1, 1] (mono) en WAV 16 bits — bibliothèque
    standard seule (pas de numpy/soundfile à embarquer pour ça)."""
    import array
    import io
    import wave
    pcm = array.array("h")
    for morceau in morceaux:
        pcm.extend(int(max(-1.0, min(1.0, float(x))) * 32767) for x in morceau)
    if not pcm:
        raise RuntimeError("Aucun échantillon audio.")
    if pcm.itemsize != 2:                                 # garde-fou plateforme exotique
        raise RuntimeError("Entier 16 bits indisponible sur cette plateforme.")
    if __import__("sys").byteorder == "big":              # le WAV est little-endian
        pcm.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(cadence)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class OmniVoice:
    """OmniVoice (k2-fsa) en local : TTS multilingue (600+ langues), CLONAGE de voix zéro-shot
    à partir d'un court échantillon, et « voix designée » par description.

    OPT-IN : `VOIX_OMNIVOICE=1` + `pip install omnivoice soundfile` (PyTorch requis, cf.
    requirements-voix-naturelle.txt). Appareil : `OMNIVOICE_DEVICE` (`cuda:0`, `mps` pour Apple
    Silicon, `xpu`, ou `cpu` par défaut — lent). Modèle : `OMNIVOICE_MODEL` (défaut
    `k2-fsa/OmniVoice`, ~600 Mo, téléchargé une fois). Mis en cache sur l'instance.

    Voix, par priorité : `voix` ou `OMNIVOICE_REF_WAV` (clone ce timbre ; `OMNIVOICE_REF_TEXT`
    = sa transcription, sinon le modèle la déduit avec Whisper), sinon `OMNIVOICE_INSTRUCT`
    (voix designée, ex. « female, low pitch »), sinon voix automatique (aléatoire).

    ⚠ LICENCES : le CODE est Apache-2.0, mais les POIDS préentraînés sont sous CC-BY-NC
    (non commercial, à cause des données d'entraînement) et son tokenizer audio est sous la
    licence communautaire Boson Higgs Audio 2. Usage PERSONNEL OK ; pas un remplaçant
    commercial de Coqui XTTS (même limite). Le DIRE honnêtement dans l'UI/README."""
    nom = "omnivoice"

    def __init__(self):
        self._modele = None                       # modèle mis en cache (paresseux)

    def disponible(self) -> bool:
        if not _drapeau("VOIX_OMNIVOICE"):
            return False
        try:
            import omnivoice  # noqa: F401 — import paresseux : présent ssi installé
        except Exception:  # noqa: BLE001 — lib absente/cassée → non disponible (honnête)
            return False
        return True

    @staticmethod
    def _args(texte, voix) -> dict:
        """Arguments de `generate()` (PUR, sans importer omnivoice → testable).

        Clone (`ref_audio`) > voix designée (`instruct`) > voix automatique (rien d'autre)."""
        kwargs = {"text": texte}
        ref = voix or os.getenv("OMNIVOICE_REF_WAV")
        if ref:
            kwargs["ref_audio"] = ref
            ref_texte = os.getenv("OMNIVOICE_REF_TEXT")
            if ref_texte:
                kwargs["ref_text"] = ref_texte
        elif os.getenv("OMNIVOICE_INSTRUCT"):
            kwargs["instruct"] = os.getenv("OMNIVOICE_INSTRUCT")
        if os.getenv("OMNIVOICE_STEPS"):
            kwargs["num_step"] = int(os.getenv("OMNIVOICE_STEPS"))
        return kwargs

    async def synthetiser(self, texte, voix, langue, format) -> tuple[bytes, str]:
        cible = (format or os.getenv("VOIX_FORMAT", "opus") or "").lower()
        return await asyncio.to_thread(self._bloquant, texte, voix, cible)

    def _bloquant(self, texte, voix, cible) -> tuple[bytes, str]:
        if self._modele is None:
            import torch
            from omnivoice import OmniVoice as Modele
            appareil = os.getenv("OMNIVOICE_DEVICE", "cpu")
            # float16 seulement hors CPU (le CPU ne le supporte pas partout).
            dtype = torch.float32 if appareil == "cpu" else torch.float16
            self._modele = Modele.from_pretrained(
                os.getenv("OMNIVOICE_MODEL", "k2-fsa/OmniVoice"),
                device_map=appareil, dtype=dtype)
        morceaux = self._modele.generate(**self._args(texte, voix))
        if not morceaux:
            raise RuntimeError("OmniVoice n'a produit aucun audio.")
        wav = _wav_pcm16([m.tolist() if hasattr(m, "tolist") else list(m) for m in morceaux],
                         24000)                          # OmniVoice sort en 24 kHz
        if cible in _FMT_OPUS:
            opus = _vers_opus(wav)
            if opus:
                return opus, "ogg"
        return wav, "wav"


# ── Registre + ordre de préférence ──────────────────────────────
REGISTRE = {f.nom: f for f in (Piper(), Kokoro(), Coqui(), OmniVoice(),
                               OpenAI(), ElevenLabs(), Gateway())}

# Défaut : SOUVERAIN d'abord (`piper`), puis les locaux-naturels OPT-IN (inertes tant que non
# installés/activés), puis les hébergés. Surchargé par VOIX_PROVIDERS. Pour PRÉFÉRER une voix
# naturelle une fois la machine prête : `VOIX_PROVIDERS=kokoro,piper` (ou `coqui,piper`).
ORDRE_DEFAUT = ["piper", "kokoro", "coqui", "omnivoice", "openai", "elevenlabs", "gateway"]


def ordre() -> list:
    """Ordre de préférence effectif (filtré sur les fournisseurs connus du registre).

    Priorité : le moteur CHOISI à la volée (page de réglage, persisté) passe en TÊTE ; vient
    ensuite l'ordre d'env `VOIX_PROVIDERS` (ou le défaut). Le choix runtime permet la bascule
    « en un clic » sans redémarrer le conteneur."""
    brut = [n.strip().lower() for n in os.getenv("VOIX_PROVIDERS", "").split(",") if n.strip()]
    noms = [n for n in (brut or ORDRE_DEFAUT) if n in REGISTRE]
    import reglages
    choisi = reglages.moteur_choisi()
    if choisi in REGISTRE:
        noms = [choisi] + [n for n in noms if n != choisi]
    return noms


def disponibles() -> list:
    """Fournisseurs configurés (binaire/modèle/clé présent), dans l'ordre de préférence."""
    return [n for n in ordre() if REGISTRE[n].disponible()]
