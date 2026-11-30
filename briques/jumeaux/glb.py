"""Écrivain GLB minimal (glTF 2.0 binaire) : numpy seulement, aucune dépendance 3D.

Un maillage = positions (N,3) float32, normales (N,3) float32, couleurs (N,3) uint8,
indices (M,) uint32 (3 par triangle). Le matériau est unique (couleurs de sommets)."""
from __future__ import annotations

import json
import struct

import numpy as np

_FLOAT, _UBYTE, _UINT = 5126, 5121, 5125
_ARRAY, _ELEMENT = 34962, 34963


def _aligne(octets: bytes, remplissage: bytes = b"\x00") -> bytes:
    return octets + remplissage * ((-len(octets)) % 4)


def ecrire_glb(maillages: list[dict], extras: dict | None = None,
               texture_jpeg: bytes | None = None) -> bytes:
    """Sérialise les maillages non vides. Lève ValueError si aucun maillage utilisable.

    Un maillage avec une clé « uv » (N,2) est TEXTURÉ (matériau 1, la photo `texture_jpeg`,
    multipliée par les couleurs de sommets) ; sans texture fournie, les « uv » sont ignorés
    et le maillage reste en couleurs de sommets (matériau 0)."""
    binaire = bytearray()
    vues, accesseurs, meshes, noeuds = [], [], [], []

    def ajoute_vue(donnees: bytes, cible: int) -> int:
        decalage = len(binaire)
        binaire.extend(_aligne(donnees))
        vues.append({"buffer": 0, "byteOffset": decalage, "byteLength": len(donnees), "target": cible})
        return len(vues) - 1

    def ajoute_acc(vue: int, type_comp: int, n: int, genre: str, **plus) -> int:
        accesseurs.append({"bufferView": vue, "componentType": type_comp, "count": n, "type": genre, **plus})
        return len(accesseurs) - 1

    for m in maillages:
        pos = np.ascontiguousarray(m["positions"], dtype="<f4").reshape(-1, 3)
        idx = np.ascontiguousarray(m["indices"], dtype="<u4").reshape(-1)
        if len(pos) == 0 or len(idx) == 0:
            continue
        nor = np.ascontiguousarray(m["normales"], dtype="<f4").reshape(-1, 3)
        col = np.asarray(m["couleurs"], dtype=np.uint8).reshape(-1, 3)
        rgba = np.ascontiguousarray(np.concatenate([col, np.full((len(col), 1), 255, np.uint8)], axis=1))
        if not (len(pos) == len(nor) == len(rgba)) or idx.max() >= len(pos) or len(idx) % 3:
            raise ValueError(f"maillage « {m.get('nom')} » incohérent")
        a_pos = ajoute_acc(ajoute_vue(pos.tobytes(), _ARRAY), _FLOAT, len(pos), "VEC3",
                           min=pos.min(axis=0).tolist(), max=pos.max(axis=0).tolist())
        a_nor = ajoute_acc(ajoute_vue(nor.tobytes(), _ARRAY), _FLOAT, len(nor), "VEC3")
        a_col = ajoute_acc(ajoute_vue(rgba.tobytes(), _ARRAY), _UBYTE, len(rgba), "VEC4", normalized=True)
        a_idx = ajoute_acc(ajoute_vue(idx.tobytes(), _ELEMENT), _UINT, len(idx), "SCALAR")
        attributs = {"POSITION": a_pos, "NORMAL": a_nor, "COLOR_0": a_col}
        materiau = 0
        if texture_jpeg is not None and m.get("uv") is not None:
            uv = np.ascontiguousarray(m["uv"], dtype="<f4").reshape(-1, 2)
            if len(uv) != len(pos):
                raise ValueError(f"maillage « {m.get('nom')} » : uv incohérents")
            attributs["TEXCOORD_0"] = ajoute_acc(ajoute_vue(uv.tobytes(), _ARRAY), _FLOAT, len(uv), "VEC2")
            materiau = 1
        meshes.append({"name": m["nom"], "primitives": [{
            "attributes": attributs, "indices": a_idx, "material": materiau, "mode": 4}]})
        noeuds.append({"name": m["nom"], "mesh": len(meshes) - 1})
    if not meshes:
        raise ValueError("aucun maillage à écrire")

    materiaux = [{"name": "sommets", "doubleSided": True, "pbrMetallicRoughness": {
        "baseColorFactor": [1, 1, 1, 1], "metallicFactor": 0.0, "roughnessFactor": 0.95}}]
    extra = {}
    if texture_jpeg is not None:
        vue_img = len(vues)
        decalage = len(binaire)
        binaire.extend(_aligne(texture_jpeg))
        vues.append({"buffer": 0, "byteOffset": decalage, "byteLength": len(texture_jpeg)})
        materiaux.append({"name": "photo", "doubleSided": True, "pbrMetallicRoughness": {
            "baseColorTexture": {"index": 0}, "baseColorFactor": [1, 1, 1, 1],
            "metallicFactor": 0.0, "roughnessFactor": 0.95}})
        extra = {"images": [{"bufferView": vue_img, "mimeType": "image/jpeg"}],
                 "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}],
                 "textures": [{"sampler": 0, "source": 0}]}
    document = {
        "asset": {"version": "2.0", "generator": "workplace/jumeaux", "extras": extras or {}},
        "scene": 0, "scenes": [{"nodes": list(range(len(noeuds)))}], "nodes": noeuds,
        "meshes": meshes, "accessors": accesseurs, "bufferViews": vues,
        "buffers": [{"byteLength": len(binaire)}],
        "materials": materiaux, **extra,
    }
    json_chunk = _aligne(json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), b" ")
    bin_chunk = _aligne(bytes(binaire))
    total = 12 + 8 + len(json_chunk) + 8 + len(bin_chunk)
    return (struct.pack("<4sII", b"glTF", 2, total)
            + struct.pack("<I4s", len(json_chunk), b"JSON") + json_chunk
            + struct.pack("<I4s", len(bin_chunk), b"BIN\x00") + bin_chunk)


def lire_entete(glb: bytes) -> dict:
    """Relit le JSON d'un GLB (pour les tests et la méta) — lève ValueError si invalide."""
    if len(glb) < 20 or glb[:4] != b"glTF":
        raise ValueError("pas un GLB")
    version, total = struct.unpack("<II", glb[4:12])
    if version != 2 or total != len(glb):
        raise ValueError("GLB corrompu (version ou longueur)")
    longueur, genre = struct.unpack("<I4s", glb[12:20])
    if genre != b"JSON":
        raise ValueError("premier bloc non JSON")
    return json.loads(glb[20:20 + longueur].decode("utf-8"))
