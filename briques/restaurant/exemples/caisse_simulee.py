#!/usr/bin/env python3
"""Caisse SIMULÉE (S281) — de bout en bout, bibliothèque standard seulement.

1. démarre un mini serveur webhook local qui VÉRIFIE la signature ;
2. pousse une addition vers la table (idempotent : l'envoie deux fois, un seul résultat) ;
3. attend l'événement « addition.payee » (le client paie par le QR / le restaurateur encaisse).

Usage : BASE=http://localhost:6010 CLE=rk_… SECRET=whsec_… TABLE=1 python3 caisse_simulee.py
Le webhook doit être déclaré dans le back-office (onglet Caisse) vers http://<cette machine>:9099/ ."""
import hashlib, hmac, json, os, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE, CLE, SECRET = os.environ["BASE"], os.environ["CLE"], os.environ["SECRET"]
TABLE = os.environ.get("TABLE", "1")
recus, vus = [], set()


def verifier(corps: str, entete: str) -> bool:
    try:
        p = dict(x.split("=", 1) for x in entete.split(","))
        if abs(time.time() - int(p["t"])) > 300:
            return False
        attendu = hmac.new(SECRET.encode(), f"{p['t']}.{corps}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(p["v1"], attendu)
    except (ValueError, KeyError):
        return False


class Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        corps = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if not verifier(corps, self.headers.get("X-Resto-Signature", "")):
            self.send_response(401); self.end_headers(); return
        ev = json.loads(corps)
        if ev["id"] not in vus:               # livraison « au moins une fois » : on dédoublonne
            vus.add(ev["id"]); recus.append(ev); print("événement reçu :", ev["type"], ev["data"])
        self.send_response(200); self.end_headers()

    def log_message(self, *a): pass


def api(methode, chemin, corps=None):
    req = urllib.request.Request(BASE + chemin, method=methode, data=json.dumps(corps).encode() if corps else None,
                                 headers={"Authorization": f"Bearer {CLE}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return r.status, json.loads(r.read())


threading.Thread(target=HTTPServer(("0.0.0.0", 9099), Hook).serve_forever, daemon=True).start()
addition = {"ref": f"SIM-{int(time.time())}", "table": TABLE,
            "lignes": [{"nom": "Plat du jour", "prix_cents": 1800, "quantite": 2}, {"nom": "Café", "prix_cents": 250}]}
print("1er envoi :", api("POST", "/api/caisse/v1/additions", addition))
print("rejeu     :", api("POST", "/api/caisse/v1/additions", addition), "(aucun doublon)")
print("Payez la table via le QR, j'attends l'événement (5 min max)…")
for _ in range(300):
    if any(e["type"] == "addition.payee" for e in recus):
        print("✅ payé :", api("GET", f"/api/caisse/v1/additions/{addition['ref']}")[1]); break
    time.sleep(1)
