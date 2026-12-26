"""Routage d'outils par embeddings — filtrer le contexte sur les outils pertinents.

Vérifie le cœur du sprint : on n'envoie au LLM que les `top_k` outils les plus proches de la
requête (similarité cosinus) PLUS un socle « toujours pertinent », avec des replis HONNÊTES
(routage inactif / non indexé / Gateway KO → on laisse passer TOUS les outils, comportement
actuel inchangé). Les embeddings sont MOCKÉS : un faux modèle déterministe (sac-de-mots sur un
petit vocabulaire) remplace l'appel Gateway — aucun réseau, reproductible.

Autonome (asyncio.run, faux client httpx) — motif du reste de core/.
    $ cd core && python3 test_routage_outils.py
"""
import asyncio

import routage_outils as r


# ── Faux modèle d'embedding : sac-de-mots sur un vocabulaire fixe ─────────────
# Chaque texte devient un vecteur multi-hot ; deux textes partageant des mots ont un
# cosinus élevé. Suffisant pour piloter le classement top_k de façon déterministe.
_VOCAB = ["calcul", "nombre", "additionne", "facture", "paiement", "agenda",
          "rendez", "vous", "mémoire", "note", "voix", "audio", "supprime", "serie"]


def _vecteur(texte: str) -> list:
    t = texte.lower()
    return [float(t.count(mot)) for mot in _VOCAB]


async def _fake_embed_lot(client, textes):
    return [_vecteur(t) for t in textes]


def _spec(nom: str, desc: str) -> dict:
    return {"type": "function", "function": {"name": nom, "description": desc}}


def _outils():
    # 4 outils découverts, chacun ancré sur un thème distinct, + un socle « en dur ».
    return [
        _spec("additionner", "calcul : additionne des nombre"),
        _spec("relancer_factures", "facture impayée : relance de paiement"),
        _spec("prochain_rdv", "agenda : prochain rendez vous"),
        _spec("noter", "mémoire : prendre une note"),
        _spec("lister_entreprises", "socle interne en dur"),
    ]


def _indexer(specs):
    """Construit l'index avec le faux modèle, ACTIF forcé. Renvoie le succès."""
    r.ACTIF = True
    r._embed_lot = _fake_embed_lot
    return asyncio.run(r.indexer(specs, client=object()))


def _noms(specs):
    return [s["function"]["name"] for s in specs]


# ── Indexation au démarrage ──────────────────────────────────────────────────

def test_indexer_construit_lindex():
    try:
        assert _indexer(_outils()) is True
        assert r._pret is True
        assert set(r._index) == set(_noms(_outils()))      # un vecteur par outil
    finally:
        r.reinitialiser()


def test_indexer_inerte_si_desactive():
    r.reinitialiser()
    r.ACTIF = False
    r._embed_lot = _fake_embed_lot
    try:
        assert asyncio.run(r.indexer(_outils(), client=object())) is False
        assert r._pret is False and not r._index            # rien indexé → repli total
    finally:
        r.reinitialiser()


def test_indexer_repli_si_gateway_ko():
    r.reinitialiser()
    r.ACTIF = True

    async def _ko(client, textes):
        return None                                         # Gateway injoignable au démarrage

    r._embed_lot = _ko
    try:
        assert asyncio.run(r.indexer(_outils(), client=object())) is False
        assert r._pret is False
    finally:
        r.reinitialiser()


# ── Filtrage à la requête ────────────────────────────────────────────────────

def test_filtre_garde_le_pertinent_et_le_socle():
    try:
        _indexer(_outils())
        socle = {"lister_entreprises"}
        out = asyncio.run(r.filtrer_outils(
            "additionne ces nombre pour moi", _outils(),
            client=object(), top_k=1, toujours=socle))
        noms = set(_noms(out))
        assert "additionner" in noms          # le plus proche de la requête
        assert socle <= noms                  # le socle « en dur » est toujours là
        assert "relancer_factures" not in noms and "prochain_rdv" not in noms
    finally:
        r.reinitialiser()


def test_filtre_preserve_lordre_dorigine():
    try:
        _indexer(_outils())
        out = asyncio.run(r.filtrer_outils(
            "facture paiement agenda rendez vous note", _outils(),
            client=object(), top_k=8, toujours=set()))
        gardes = _noms(out)
        attendu = [n for n in _noms(_outils()) if n in gardes]
        assert gardes == attendu              # ordre d'entrée conservé → préfixe cacheable
    finally:
        r.reinitialiser()


# ── Requête de routage : contexte pour les confirmations de gate ─────────────

def test_requete_message_seul():
    assert r.requete_depuis_messages(
        [{"role": "user", "content": "additionne ces nombre"}]) == "additionne ces nombre"


def test_requete_enrichie_par_assistant_precedent():
    # « oui » seul n'a aucun mot-clé ; l'invite de l'assistant restate l'action → conservée.
    msgs = [
        {"role": "user", "content": "supprime la serie X"},
        {"role": "assistant", "content": "Je vais supprimer la serie X. Confirmes-tu ?"},
        {"role": "user", "content": "oui"},
    ]
    req = r.requete_depuis_messages(msgs)
    assert "supprimer" in req and "serie" in req and "oui" in req


def test_requete_ignore_precedent_non_assistant():
    msgs = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    assert r.requete_depuis_messages(msgs) == "b"      # précédent = user → pas d'enrichissement


def test_requete_gere_multimodal():
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "regarde"},
        {"type": "image_url", "image_url": {"url": "data:..."}}]}]
    assert r.requete_depuis_messages(msgs) == "regarde"


def test_requete_vide():
    assert r.requete_depuis_messages([]) == ""


def test_confirmation_gate_garde_loutil_en_attente():
    """LE correctif : au « oui » de confirmation, l'outil de suppression EN ATTENTE reste présenté
    grâce au contexte du message assistant précédent (sinon il tombe hors du top_k)."""
    outils = _outils() + [_spec("supprimer_serie", "supprime une serie du studio")]
    try:
        _indexer(outils)
        msgs = [
            {"role": "user", "content": "supprime la serie X"},
            {"role": "assistant", "content": "Je vais supprimer la serie. Confirmes-tu ?"},
            {"role": "user", "content": "oui"},
        ]
        # AVANT correctif (requête = « oui » seul) : l'outil tombe.
        sans = asyncio.run(r.filtrer_outils("oui", outils, client=object(), top_k=1, toujours=set()))
        assert "supprimer_serie" not in _noms(sans)
        # APRÈS (requête enrichie) : l'outil en attente est conservé.
        avec = asyncio.run(r.filtrer_outils(
            r.requete_depuis_messages(msgs), outils, client=object(), top_k=1, toujours=set()))
        assert "supprimer_serie" in _noms(avec)
    finally:
        r.reinitialiser()


def test_filtre_repli_total_si_non_pret():
    r.reinitialiser()                          # jamais indexé
    tous = _outils()
    out = asyncio.run(r.filtrer_outils("peu importe", tous, client=object()))
    assert out is tous                         # liste INCHANGÉE (comportement actuel)


def test_filtre_repli_si_embedding_requete_echoue():
    try:
        _indexer(_outils())

        async def _ko(client, textes):
            return None                        # la Gateway tombe au moment de la requête

        r._embed_lot = _ko
        tous = _outils()
        out = asyncio.run(r.filtrer_outils("additionne", tous, client=object()))
        assert out is tous                     # repli honnête : on laisse tout passer
    finally:
        r.reinitialiser()


def test_filtre_repli_sur_requete_vide():
    try:
        _indexer(_outils())
        tous = _outils()
        out = asyncio.run(r.filtrer_outils("   ", tous, client=object()))
        assert out is tous                     # rien à router → on ne filtre pas
    finally:
        r.reinitialiser()


def test_selectionner_est_pur_et_borne_au_top_k():
    # Cœur pur, sans Gateway : on pose l'index à la main et on vérifie le bornage.
    try:
        r.ACTIF = True
        r._index = {n: r._normaliser(_vecteur(d))
                    for n, d in [("additionner", "calcul nombre additionne"),
                                 ("relancer_factures", "facture paiement"),
                                 ("prochain_rdv", "agenda rendez vous")]}
        r._pret = True
        out = r.selectionner(_vecteur("calcul nombre"),
                             [_spec("additionner", ""), _spec("relancer_factures", ""),
                              _spec("prochain_rdv", "")],
                             top_k=1, toujours=set())
        assert _noms(out) == ["additionner"]   # un seul, le plus proche
    finally:
        r.reinitialiser()


# ── S290 : consigne de requête (qwen3) et muscle déporté ──────────────────────
def test_consigne_seulement_pour_qwen3():
    assert r.consigne("embedding/qwen3-0.6b").startswith("Instruct:")
    assert r.consigne("embedding/all-minilm") == ""


def _muscle(panne: bool):
    """Indexe en local + muscle, puis filtre avec le muscle prêt. Renvoie les modèles interrogés."""
    specs, vus = _outils(), []

    async def faux(client, textes, modele=None):
        vus.append(modele)
        return None if (panne and modele and len(textes) == 1) else [_vecteur(t) for t in textes]

    ancien, r._embed_lot, r.MODELE_MUSCLE = r._embed_lot, faux, "embedding/muscle"

    async def scenario():
        assert await r.indexer(specs, client=object())
        premier = await r.filtrer_outils("relance la facture", specs, client=object(), top_k=1, muscle=True)
        if r._tache_muscle:
            await r._tache_muscle
        vus.clear()
        second = await r.filtrer_outils("relance la facture", specs, client=object(), top_k=1, muscle=True)
        return premier, second

    try:
        r.ACTIF = True
        premier, second = asyncio.run(scenario())
    finally:
        r._embed_lot, r.MODELE_MUSCLE = ancien, ""
        r.reinitialiser()
    assert [r._nom(s) for s in premier] == [r._nom(s) for s in second] == ["relancer_factures"]
    return vus


def test_muscle_pret_et_indexe_sert_la_requete():
    assert _muscle(panne=False) == ["embedding/muscle"]


def test_muscle_en_panne_repli_local():
    assert _muscle(panne=True) == ["embedding/muscle", None]


if __name__ == "__main__":
    for nom, fn in list(globals().items()):
        if nom.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {nom}")
    print("\n✅ TOUS LES TESTS PASSENT")


# ── Nouvelles tentatives d'indexation (Gateway/Ollama pas prêts au démarrage du Cœur) ─────────

def _embed_qui_echoue_n_fois(n):
    appels = {"n": 0}
    async def embed(client, textes):
        appels["n"] += 1
        return None if appels["n"] <= n else [_vecteur(t) for t in textes]
    return embed, appels


async def _sans_attente(_s):
    return None


def test_reessai_finit_par_indexer():
    r.reinitialiser(); r.ACTIF = True
    r._embed_lot, appels = _embed_qui_echoue_n_fois(2)
    try:
        ok = asyncio.run(r.reessayer_indexation(_outils(), delais=(1, 1, 1, 1),
                                                dormir=_sans_attente, client=object()))
        assert ok is True and r._pret is True and appels["n"] == 3
    finally:
        r.reinitialiser()


def test_reessai_est_borne_et_n_indexe_rien_si_toujours_ko():
    r.reinitialiser(); r.ACTIF = True
    r._embed_lot, appels = _embed_qui_echoue_n_fois(99)
    try:
        ok = asyncio.run(r.reessayer_indexation(_outils(), delais=(1, 1, 1),
                                                dormir=_sans_attente, client=object()))
        assert ok is False and r._pret is False and appels["n"] == 3   # une tentative / délai
    finally:
        r.reinitialiser()


def test_reessai_inerte_si_routage_desactive_ou_deja_pret():
    r.reinitialiser(); r.ACTIF = False
    r._embed_lot, appels = _embed_qui_echoue_n_fois(0)
    try:
        assert asyncio.run(r.reessayer_indexation(_outils(), delais=(1,), dormir=_sans_attente,
                                                  client=object())) is False
        assert appels["n"] == 0                       # désactivé : aucun appel Gateway
    finally:
        r.reinitialiser()


# ── Indexation PAR LOTS (un seul gros lot dépassait le délai sur Ollama CPU : ~0,15 s/outil) ──

def test_indexer_decoupe_en_lots():
    r.reinitialiser(); r.ACTIF = True
    tailles = []
    async def embed(client, textes):
        tailles.append(len(textes))
        return [_vecteur(t) for t in textes]
    r._embed_lot = embed
    specs = [_spec(f"outil_{i}", f"theme numero {i}") for i in range(70)]
    try:
        assert asyncio.run(r.indexer(specs, client=object())) is True
        assert tailles == [r.TAILLE_LOT_EMBED] * (70 // r.TAILLE_LOT_EMBED) + \
            ([70 % r.TAILLE_LOT_EMBED] if 70 % r.TAILLE_LOT_EMBED else [])
        assert len(r._index) == 70
    finally:
        r.reinitialiser()


def test_un_lot_en_echec_laisse_l_index_vide():
    r.reinitialiser(); r.ACTIF = True
    appels = {"n": 0}
    async def embed(client, textes):
        appels["n"] += 1
        return None if appels["n"] == 2 else [_vecteur(t) for t in textes]
    r._embed_lot = embed
    specs = [_spec(f"outil_{i}", f"theme {i}") for i in range(r.TAILLE_LOT_EMBED * 3)]
    try:
        assert asyncio.run(r.indexer(specs, client=object())) is False
        assert r._pret is False and not r._index      # tout ou rien : jamais d'index partiel
    finally:
        r.reinitialiser()


# ── Rattrapage lexical + outils récents (incident Telegram 2026-11-24) ───────────────────────
# « Retente le résumer » : l'embedding (all-minilm, anglophone) laissait `video_resumer` hors du
# top_k → l'assistant répondait « je n'ai pas d'outil » alors qu'il existait.

def _catalogue_bruit(n=40):
    return [_spec(f"bruit_{i}", f"theme sans rapport numero {i}") for i in range(n)] + \
           [_spec("video_resumer", "Résume une vidéo à partir d'une URL")]


def test_un_mot_du_message_present_dans_le_nom_d_un_outil_le_garde():
    r.reinitialiser(); r.ACTIF = True
    r._index.update({s["function"]["name"]: r._normaliser([1.0, 0.0, 0.0, 0.0])
                     for s in _catalogue_bruit()})
    # vecteur de requête orthogonal à tous les outils → l'embedding seul ne peut rien choisir
    gardes = r.selectionner([0.0, 0.0, 0.0, 1.0], _catalogue_bruit(), top_k=3,
                            toujours=set(), requete="Retente le résumer")
    try:
        assert "video_resumer" in _noms(gardes)
    finally:
        r.reinitialiser()


def test_le_rattrapage_lexical_est_borne():
    r.reinitialiser(); r.ACTIF = True
    outils_ = [_spec(f"agenda_action_{i}", "x") for i in range(30)]
    r._index.update({s["function"]["name"]: r._normaliser([1.0, 0.0]) for s in outils_})
    gardes = r.selectionner([0.0, 1.0], outils_, top_k=2, toujours=set(),
                            requete="mon agenda action")
    try:
        assert len(gardes) <= 2 + r.MAX_LEXICAL
    finally:
        r.reinitialiser()


def test_un_mot_trop_banal_ne_declenche_pas_le_rattrapage():
    # « creer » figure dans plus de MAX_DF noms : il ne doit pas inonder la liste.
    r.reinitialiser(); r.ACTIF = True
    outils_ = [_spec(f"creer_chose_{i}", "x") for i in range(r.MAX_DF + 5)]
    r._index.update({s["function"]["name"]: r._normaliser([1.0, 0.0]) for s in outils_})
    gardes = r.selectionner([0.0, 1.0], outils_, top_k=1, toujours=set(), requete="creer")
    try:
        assert len(gardes) <= 1
    finally:
        r.reinitialiser()


def test_outils_recents_lit_les_appels_des_derniers_tours():
    msgs = [
        {"role": "user", "content": "résume"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"function": {"name": "video_resumer", "arguments": "{}"}}]},
        {"role": "tool", "name": "video_resumer", "content": "{}"},
        {"role": "assistant", "content": "voilà"},
        {"role": "user", "content": "et en anglais ?"},
    ]
    assert r.outils_recents(msgs) == {"video_resumer"}
    assert r.outils_recents([]) == set()
    assert r.outils_recents([{"role": "user", "content": "x"}]) == set()
