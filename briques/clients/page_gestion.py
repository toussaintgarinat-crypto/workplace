"""La page de gestion (servie à travers le Cœur, `/clients-app/e/{entreprise}/`).

Elle ne contient aucune donnée : tout vient d'appels préfixés par `window.CLIENTS_API_BASE`.
Le texte est toujours posé par `textContent`.
"""

PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Clients</title>
<style>
body{font:15px/1.5 system-ui,sans-serif;margin:0;padding:1rem;color:#eee;background:#17171a}
h2{font-size:1.05rem;margin:1.2rem 0 .5rem}
.carte{border:1px solid #38383f;border-radius:10px;padding:.8rem;margin:.6rem 0}
.afaire{color:#f2b84b}.sourdine{color:#9a9aa3}
input,select,button{font:inherit;padding:.4rem .5rem;margin:.15rem;border-radius:7px;border:1px solid #4a4a52;background:#222228;color:#eee}
button{cursor:pointer}a{color:#8ab4ff}#message{position:sticky;top:0;background:#17171a;padding:.3rem 0;min-height:1.5rem;word-break:break-all}
.ligne{display:flex;flex-wrap:wrap;align-items:center;gap:.2rem}
</style></head><body>
<div id="message" role="status"></div>
<h2>Nouveau projet</h2>
<div class="carte">
  <div class="ligne"><select id="devis" aria-label="Devis"></select>
    <input id="titre" placeholder="Titre vu par le client" size="32">
    <select id="modele" aria-label="Échéancier">
      <option value="site">Site : 40 % puis 60 %</option>
      <option value="lots">Projet par lots</option>
      <option value="etale">Paiement étalé</option></select></div>
  <div id="lignes"></div>
  <div class="ligne"><button id="ajouter" type="button">＋ étape</button>
    <span id="reste" class="sourdine"></span><button id="creer" type="button">Créer le projet</button></div>
</div>
<h2>Projets</h2>
<div id="projets"></div>
<script>
const BASE = window.CLIENTS_API_BASE || '', VENTURE = window.CLIENTS_VENTURE || '';
const ETATS = {a_venir:'à venir', livree:'livrée, le client doit valider', validee:'validée',
  emission:'facture en préparation', facturee:'facturée', payee:'payée'};
let DEVIS = [];
const $ = id => document.getElementById(id);
const euros = c => (c / 100).toLocaleString('fr-FR', {style: 'currency', currency: 'EUR'});
const centimes = v => Math.round(parseFloat(String(v).replace(/\\s/g, '').replace(',', '.')) * 100);
function el(nom, texte, classe) {
  const e = document.createElement(nom);
  if (texte !== undefined) e.textContent = texte;
  if (classe) e.className = classe;
  return e;
}
function bouton(texte, action) {
  const b = el('button', texte); b.type = 'button';
  b.addEventListener('click', async () => {
    b.disabled = true;
    try { await action(); } catch (x) { dire(x.message); }
    b.disabled = false;
  });
  return b;
}
const dire = t => { $('message').textContent = t; };
async function api(chemin, methode, corps) {
  const r = await fetch(BASE + chemin, {method: methode || 'GET',
    headers: corps ? {'Content-Type': 'application/json'} : {}, body: corps ? JSON.stringify(corps) : undefined});
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Erreur ' + r.status);
  return d;
}
const totalDevis = () => { const d = DEVIS.find(x => x.id === $('devis').value); return d ? Math.round(d.montant_ht * 100) : 0; };

function ligne(libelle, montant, condition) {
  const l = el('div', undefined, 'ligne');
  const lib = el('input'); lib.placeholder = 'Libellé'; lib.value = libelle; lib.size = 28;
  const ht = el('input'); ht.placeholder = '€ HT'; ht.size = 9; ht.inputMode = 'decimal';
  ht.value = montant ? (montant / 100).toFixed(2) : '';
  ht.addEventListener('input', reste);
  const cond = el('select');
  [['accord', 'à l’accord'], ['validation', 'après validation'], ['date', 'à date fixe']].forEach(([v, t]) => {
    const o = el('option', t); o.value = v; cond.appendChild(o); });
  cond.value = condition;
  const date = el('input'); date.type = 'date';
  const voir = () => { date.hidden = cond.value !== 'date'; };
  cond.addEventListener('change', voir); voir();
  const oter = bouton('✕', () => { l.remove(); reste(); });
  l.append(lib, ht, cond, date, oter);
  l.lire = () => ({libelle: lib.value, ht_cents: centimes(ht.value) || 0, condition: cond.value, date_due: date.value || null});
  $('lignes').appendChild(l);
}
function reste() {
  const r = totalDevis() - [...$('lignes').children].reduce((s, l) => s + l.lire().ht_cents, 0);
  $('reste').textContent = r ? 'Reste à répartir : ' + euros(r) : 'Total HT juste : ' + euros(totalDevis());
}
function proposer() {
  $('lignes').textContent = '';
  const t = totalDevis(), m = $('modele').value;
  if (m === 'site') {
    const a = Math.round(t * 0.4);
    ligne('Acompte à la commande', a, 'accord'); ligne('Solde à la livraison', t - a, 'validation');
  } else if (m === 'lots') {
    ligne('Acompte à la commande', 0, 'accord'); ligne('Lot 1', 0, 'validation');
  } else {
    ligne('Premier versement', 0, 'accord'); ligne('Deuxième versement', 0, 'date');
  }
  reste();
}

function carte(p) {
  const c = el('div', undefined, 'carte');
  c.append(el('strong', p.titre), el('span', ' · ' + p.devis.numero + ' · ' + p.devis.client, 'sourdine'),
           el('div', 'À faire : ' + p.a_faire, 'afaire'));
  if (p.preuve) c.appendChild(el('div', (p.statut === 'accepte' ? 'Accepté' : 'Refusé') + ' par ' + p.preuve.nom +
    ' le ' + new Date(p.preuve.date).toLocaleString('fr-FR'), 'sourdine'));
  const url = '/projets/' + p.id;
  const lien = el('div', undefined, 'ligne');
  lien.append(bouton('Copier un nouveau lien client', async () => {
    const d = await api(url + '/lien', 'POST');
    try { await navigator.clipboard.writeText(d.lien); dire('Lien copié : ' + d.lien); }
    catch (x) { dire('Lien à copier : ' + d.lien); }
    await charger();
  }), bouton('Révoquer le lien', async () => { await api(url + '/lien', 'DELETE'); dire('Lien révoqué.'); await charger(); }));
  if (p.statut !== 'accepte') lien.appendChild(bouton('Supprimer le projet', async () => {
    if (!confirm('Supprimer ce projet et son lien ?')) return;
    await api(url, 'DELETE'); dire('Projet supprimé.'); await charger();
  }));
  c.appendChild(lien);
  p.etapes.forEach(e => {
    const l = el('div', undefined, 'ligne');
    l.appendChild(el('span', e.rang + '. ' + e.libelle + ' — ' + euros(e.montant_cents) + ' · ' + ETATS[e.etat] +
      (e.facture_numero ? ' (' + e.facture_numero + ')' : '') +
      (e.prelevement && !e.prelevement.startsWith('refuse:') ? ' · prélèvement en cours' : '')));
    e.livrables.forEach(x => { const a = el('a', x.note || x.url); a.href = x.url; a.target = '_blank';
      a.rel = 'noopener noreferrer'; l.appendChild(a); });
    if (p.statut === 'accepte') {
      const e_url = url + '/etapes/' + e.rang;
      l.appendChild(bouton('Déposer un livrable', async () => {
        const u = prompt('Adresse du livrable (https://…)'); if (!u) return;
        await api(e_url + '/livrable', 'POST', {url: u, note: prompt('Note pour le client') || ''});
        dire('Livrable déposé.'); await charger();
      }));
      if (e.etat === (e.condition === 'validation' ? 'validee' : 'a_venir'))
        l.appendChild(bouton('Demander le paiement', async () => {
          if (!confirm('Émettre la facture de ' + euros(e.montant_cents) + ' et l’envoyer au client ? Elle sera définitive.')) return;
          const d = await api(e_url + '/paiement', 'POST'); dire(d.message); await charger();
        }));
      const enCours = e.prelevement && !e.prelevement.startsWith('refuse:');
      if (e.etat === 'facturee') l.appendChild(bouton('Renvoyer l’e-mail', async () => {
        const d = await api(e_url + '/renvoyer', 'POST'); dire(d.message);
      }));
      if (e.etat === 'facturee' && p.mandat && !enCours)
        l.appendChild(bouton('Prélever', async () => {
          if (!confirm('Prélever ' + euros(e.montant_cents) + ' sur le compte du client ? Il doit avoir reçu la facture.')) return;
          const d = await api(e_url + '/prelever', 'POST'); dire(d.message); await charger();
        }));
      if (e.etat === 'facturee' && !enCours)
        l.appendChild(bouton('Paiement reçu', async () => {
          if (!confirm('Enregistrer le paiement de ' + euros(e.montant_cents) + ' ?')) return;
          await api(e_url + '/paye', 'POST'); dire('Paiement enregistré.'); await charger();
        }));
    }
    if (e.alerte) l.appendChild(bouton('Alerte traitée', async () => {
      await api(url + '/etapes/' + e.rang + '/alerte', 'DELETE'); await charger();
    }));
    c.appendChild(l);
  });
  if (p.statut === 'accepte') c.appendChild(bouton(p.livraison_finale ? 'Changer la livraison finale' : 'Livraison finale', async () => {
    const u = prompt('Adresse de la livraison finale (visible une fois tout payé)', p.livraison_finale || ''); if (!u) return;
    await api(url + '/livraison', 'POST', {url: u}); dire('Livraison finale enregistrée.'); await charger();
  }));
  return c;
}
async function charger() {
  const projets = await api('/projets?venture_id=' + encodeURIComponent(VENTURE));
  $('projets').textContent = '';
  if (!projets.length) $('projets').appendChild(el('p', 'Aucun projet pour l’instant.', 'sourdine'));
  projets.forEach(p => $('projets').appendChild(carte(p)));
}
async function chargerDevis() {
  DEVIS = await api('/devis?venture_id=' + encodeURIComponent(VENTURE));
  $('devis').textContent = '';
  if (!DEVIS.length) { const o = el('option', 'Aucun devis : crée-le dans Forge'); o.value = ''; $('devis').appendChild(o); }
  DEVIS.forEach(d => { const o = el('option', d.numero + ' — ' + d.client + ' — ' + euros(Math.round(d.montant_ht * 100)) + ' HT');
    o.value = d.id; $('devis').appendChild(o); });
  proposer();
}
$('devis').addEventListener('change', proposer);
$('modele').addEventListener('change', proposer);
$('ajouter').addEventListener('click', () => { ligne('', 0, 'validation'); reste(); });
$('creer').addEventListener('click', async () => {
  $('creer').disabled = true;
  try {
    await api('/projets', 'POST', {venture_id: VENTURE, devis_id: $('devis').value, titre: $('titre').value,
      modele: $('modele').value, etapes: [...$('lignes').children].map(l => l.lire())});
    $('titre').value = ''; dire('Projet créé. Copie son lien pour le client.'); await charger();
  } catch (x) { dire(x.message); }
  $('creer').disabled = false;
});
if (window.CLIENTS_API_BASE) Promise.all([chargerDevis(), charger()]).catch(x => dire(x.message));
else dire('Cette page s’ouvre depuis l’onglet « Clients » d’une entreprise, dans le Cœur.');
</script></body></html>
"""
