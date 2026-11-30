"""Location d'un GPU à l'heure chez RunPod (S252) — client + garde-fous de coût.

Pourquoi ici : l'entraînement d'un Gaussian Splatting exige un GPU NVIDIA (CUDA) que ni le Mac
Intel ni le HP n'ont. On LOUE un pod le temps d'un calcul, puis on le DÉTRUIT. Un pod oublié
coûte de l'argent : toute la conception sert donc à garantir l'arrêt.

API (schéma officiel https://docs.runpod.io/api-reference/openapi.json, vérifié 2026-11-30) :
  base https://rest.runpod.io/v1 · auth `Authorization: Bearer <clé>`
  POST /pods → 201 (Pod)  ·  GET /pods/{id}  ·  DELETE /pods/{id}
  Pod.desiredStatus ∈ RUNNING | EXITED | TERMINATED ; costPerHr ; publicIp ; portMappings.

Garde-fous (tous testés sans réseau, transport httpx injectable) :
  • pas de clé → `GpuIndisponible` (jamais de faux calcul) ;
  • plafond de prix horaire (`RUNPOD_PRIX_MAX_HEURE`, défaut 1.0 $/h) : un pod plus cher que
    le plafond est DÉTRUIT aussitôt et la tâche refusée ;
  • durée maximale (`RUNPOD_DUREE_MAX_MIN`, défaut 90) : `session()` détruit le pod à l'échéance ;
  • `session()` détruit le pod dans TOUS les cas (succès, erreur, annulation) ;
  • le coût estimé est rendu avec le résultat (durée réelle × costPerHr), jamais inventé.

Ce module ne sait PAS entraîner : il fournit la machine. La chaîne (COLMAP + entraînement)
tourne dans l'image du pod et reste à construire (cf. docs/sprints/S252-video-vers-jumeau.md).
"""
import asyncio
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Optional

import httpx

BASE = "https://rest.runpod.io/v1"
# 24 Go de VRAM : la valeur visée par l'article de Gaussian Splatting. Surchargé par l'env.
GPU_DEFAUT = "NVIDIA GeForce RTX 4090"


class GpuIndisponible(RuntimeError):
    """GPU loué impossible (clé absente, refus, plafond de prix dépassé, délai dépassé)."""


@dataclass
class Pod:
    id: str
    cout_heure: float
    ip: Optional[str]
    ports: dict
    debut: float                                  # time.monotonic() à la création


def _flottant(nom: str, defaut: float) -> float:
    try:
        return float(os.getenv(nom, defaut))
    except ValueError:
        return defaut


class RunPod:
    def __init__(self, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._transport = transport               # injectable pour les tests

    # ── configuration ───────────────────────────────────────────
    @staticmethod
    def disponible() -> bool:
        return bool(os.getenv("RUNPOD_API_KEY"))

    @staticmethod
    def prix_max_heure() -> float:
        return _flottant("RUNPOD_PRIX_MAX_HEURE", 1.0)

    @staticmethod
    def duree_max_s() -> float:
        return _flottant("RUNPOD_DUREE_MAX_MIN", 90.0) * 60

    def _client(self) -> httpx.AsyncClient:
        cle = os.getenv("RUNPOD_API_KEY")
        if not cle:
            raise GpuIndisponible("RUNPOD_API_KEY absente : aucun GPU loué (pas de faux calcul).")
        return httpx.AsyncClient(base_url=BASE, timeout=30, transport=self._transport,
                                 headers={"Authorization": f"Bearer {cle}"})

    # ── cycle de vie d'un pod ───────────────────────────────────
    async def creer(self, image: str, *, nom: str = "jumeaux", env: Optional[dict] = None,
                    commande: Optional[list] = None, ports: Optional[list] = None,
                    disque_go: int = 40) -> Pod:
        """Loue un pod. Refuse (et DÉTRUIT) si le prix dépasse le plafond horaire."""
        types = [t.strip() for t in os.getenv("RUNPOD_GPU_TYPES", GPU_DEFAUT).split(",") if t.strip()]
        corps = {"name": nom, "imageName": image, "gpuTypeIds": types, "gpuCount": 1,
                 "cloudType": os.getenv("RUNPOD_CLOUD", "COMMUNITY"),
                 "containerDiskInGb": disque_go, "volumeInGb": 0,
                 "ports": ports or ["22/tcp"], "env": env or {}}
        if commande:
            corps["dockerStartCmd"] = commande
        async with self._client() as c:
            r = await c.post("/pods", json=corps)
            if r.status_code >= 400:
                raise GpuIndisponible(f"RunPod a refusé la location ({r.status_code}) : "
                                      f"{r.text[:200]}")
            p = r.json()
        pod = Pod(id=p["id"], cout_heure=float(p.get("costPerHr") or 0.0), ip=p.get("publicIp"),
                  ports=p.get("portMappings") or {}, debut=time.monotonic())
        if pod.cout_heure <= 0 or pod.cout_heure > self.prix_max_heure():
            # Prix inconnu (0) ou au-dessus du plafond : on ne garde pas un pod au coût non maîtrisé.
            await self.detruire(pod.id)
            raise GpuIndisponible(
                f"Pod refusé : {pod.cout_heure} $/h (plafond {self.prix_max_heure()} $/h ; "
                "un prix nul ou absent est traité comme inconnu).")
        return pod

    async def lire(self, pod_id: str) -> dict:
        async with self._client() as c:
            r = await c.get(f"/pods/{pod_id}")
            r.raise_for_status()
            return r.json()

    async def detruire(self, pod_id: str) -> bool:
        """Détruit le pod (idempotent : un pod déjà parti = succès). Réessaie 3 fois."""
        derniere = ""
        for essai in range(3):
            try:
                async with self._client() as c:
                    r = await c.delete(f"/pods/{pod_id}")
                if r.status_code < 300 or r.status_code == 404:
                    return True
                derniere = f"{r.status_code} {r.text[:120]}"
            except httpx.HTTPError as e:
                derniere = repr(e)
            await asyncio.sleep(0 if self._transport else 2 * (essai + 1))
        raise GpuIndisponible(
            f"⚠ POD {pod_id} NON DÉTRUIT ({derniere}) : à supprimer à la main sur runpod.io "
            "pour ne pas payer.")

    async def attendre_pret(self, pod: Pod, delai_s: float = 600, pas_s: float = 5) -> dict:
        """Attend que le pod soit RUNNING avec une IP publique, dans la limite du délai."""
        fin = time.monotonic() + delai_s
        while time.monotonic() < fin:
            etat = await self.lire(pod.id)
            if etat.get("desiredStatus") in ("EXITED", "TERMINATED"):
                raise GpuIndisponible(f"Le pod s'est arrêté ({etat.get('desiredStatus')}).")
            if etat.get("desiredStatus") == "RUNNING" and etat.get("publicIp"):
                pod.ip, pod.ports = etat["publicIp"], etat.get("portMappings") or {}
                return etat
            await asyncio.sleep(0 if self._transport else pas_s)
        raise GpuIndisponible("Le pod n'est pas prêt dans le délai imparti.")

    @asynccontextmanager
    async def session(self, image: str, **kw):
        """Loue un pod, le rend, et le DÉTRUIT à la sortie quoi qu'il arrive.
        Le corps du `async with` est interrompu à l'échéance `duree_max_s()`."""
        pod = await self.creer(image, **kw)
        try:
            async with asyncio.timeout(self.duree_max_s()):
                yield pod
        except TimeoutError as e:
            raise GpuIndisponible(f"Durée maximale dépassée ({self.duree_max_s() / 60:.0f} min) : "
                                  "pod détruit.") from e
        finally:
            await self.detruire(pod.id)

    @staticmethod
    def cout_estime(pod: Pod) -> float:
        """Coût approximatif = temps écoulé × tarif horaire. Une ESTIMATION (la facture RunPod
        fait foi : démarrage, disque et arrondis ne sont pas modélisés)."""
        return round((time.monotonic() - pod.debut) / 3600 * pod.cout_heure, 4)
