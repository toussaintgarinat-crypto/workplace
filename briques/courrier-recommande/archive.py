"""Archivage des PDF (courrier, preuve de dépôt, scan AR). Intégrité : sha256 vérifié à la lecture.

v1 : volume local (COURRIER_ARCHIVE_DIR). Interface `deposer/lire` volontairement étroite pour
brancher plus tard le stockage objet chiffré (motif briques/livraison/client_executeur.py) —
décision de stockage laissée ouverte (voir plan)."""
from __future__ import annotations

import hashlib
import os
import re

DIR = os.getenv("COURRIER_ARCHIVE_DIR", "/data/archive")
_OK = re.compile(r"^[0-9a-f]{16}/[a-z_]+\.pdf$")


def deposer(courrier_id: str, nature: str, pdf: bytes) -> str:
    """nature : courrier | preuve_depot | scan_ar. -> clé d'archive."""
    cle = f"{courrier_id}/{nature}.pdf"
    if not _OK.match(cle):
        raise ValueError("clé d'archive invalide")
    chemin = os.path.join(DIR, cle)
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    with open(chemin, "wb") as f:
        f.write(pdf)
    with open(chemin + ".sha256", "w") as f:
        f.write(hashlib.sha256(pdf).hexdigest())
    return cle


def lire(cle: str) -> bytes:
    if not _OK.match(cle):
        raise ValueError("clé d'archive invalide")
    chemin = os.path.join(DIR, cle)
    with open(chemin, "rb") as f:
        data = f.read()
    with open(chemin + ".sha256") as f:
        if hashlib.sha256(data).hexdigest() != f.read().strip():
            raise ValueError("intégrité compromise")
    return data
