/* S284 — interface Hygiène (HACCP). Monte dans un élément : HygieneUI.monter(el, {resto, entetes, patron, par}).
   Utilisée par le back-office (patron) ET par la page /hygiene (équipe : saisie seulement).
   Outil de SUIVI : n'atteste pas la conformité réglementaire. */
(function(){
const TX = {
 fr:{titre:'Hygiène (HACCP)', alertes:'Alertes', aucune_alerte:'Aucune alerte.', temp:'Températures', relever:'Relever', valeur:'°C',
  retard:'à relever', ok:'conforme', hors:'HORS PLAGE', jamais:'jamais relevé', action_q:'Température hors plage ! Action corrective (ex. porte mal fermée, produits déplacés) :',
  net:'Plan de nettoyage', fait:'Fait', du:'à faire', lots:'Lots & DLC', nouveau_lot:'Réceptionner un lot', produit:'Produit', fournisseur:'Fournisseur',
  numero:'N° de lot', origine:'Origine', dlc:'DLC', qte:'Quantité', jours:'DLC après ouverture (jours)', photo:'📷 Lire l’étiquette (IA)', ajouter:'Enregistrer le lot',
  ouvrir:'Ouvrir', consomme:'Consommé', jete:'Jeté', etiquette:'Étiquette', perime:'PÉRIMÉ', bientot:'DLC proche', en_stock:'en stock', ouvert:'ouvert',
  reglages:'Réglages (patron)', appareil:'Nouvel appareil', nom:'Nom', type:'Type', tmin:'Min °C', tmax:'Max °C', freq:'Relevé toutes les (h)',
  tache:'Nouvelle tâche', zone:'Zone', frequence:'Fréquence', suppr:'Retirer', dossier:'Dossier de contrôle (DDPP)', du_lbl:'Du', au_lbl:'Au',
  csv:'Exporter CSV', imprimer:'Version imprimable / PDF', aide_dossier:'Tout l’historique (relevés, nettoyages, lots) en un clic le jour d’un contrôle.',
  avertissement:'Outil de suivi : il ne remplace pas votre plan de maîtrise sanitaire et n’atteste pas la conformité.', ia_verif:'Proposition de l’IA : vérifiez avant d’enregistrer.',
  lu_ia:'lu par IA', vide:'Rien pour l’instant.', frigo:'Frigo', congelateur:'Congélateur', chaud:'Maintien au chaud', autre:'Autre',
  quotidien:'Quotidien', hebdo:'Hebdomadaire', mensuel:'Mensuel', erreur:'Erreur', dernier:'dernier'},
 en:{titre:'Hygiene (HACCP)', alertes:'Alerts', aucune_alerte:'No alerts.', temp:'Temperatures', relever:'Log', valeur:'°C',
  retard:'due', ok:'in range', hors:'OUT OF RANGE', jamais:'never logged', action_q:'Out of range! Corrective action taken:',
  net:'Cleaning plan', fait:'Done', du:'due', lots:'Lots & expiry', nouveau_lot:'Receive a lot', produit:'Product', fournisseur:'Supplier',
  numero:'Lot no.', origine:'Origin', dlc:'Use-by', qte:'Quantity', jours:'Use-by after opening (days)', photo:'📷 Read the label (AI)', ajouter:'Save lot',
  ouvrir:'Open', consomme:'Used up', jete:'Discarded', etiquette:'Label', perime:'EXPIRED', bientot:'Expires soon', en_stock:'in stock', ouvert:'opened',
  reglages:'Settings (owner)', appareil:'New device', nom:'Name', type:'Type', tmin:'Min °C', tmax:'Max °C', freq:'Log every (h)',
  tache:'New task', zone:'Area', frequence:'Frequency', suppr:'Remove', dossier:'Inspection file', du_lbl:'From', au_lbl:'To',
  csv:'Export CSV', imprimer:'Printable / PDF', aide_dossier:'Full history (readings, cleaning, lots) in one click on inspection day.',
  avertissement:'Tracking tool: it does not replace your food-safety plan and does not certify compliance.', ia_verif:'AI proposal: check before saving.',
  lu_ia:'read by AI', vide:'Nothing yet.', frigo:'Fridge', congelateur:'Freezer', chaud:'Hot holding', autre:'Other',
  quotidien:'Daily', hebdo:'Weekly', mensuel:'Monthly', erreur:'Error', dernier:'last'}
};
const esc = s => String(s==null?'':s).replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const langue = () => (localStorage.getItem('resto_lang')||'fr')==='en' ? 'en' : 'fr';

function monter(el, o){
  const t = k => TX[langue()][k] || k;
  const api = (chemin, opt) => fetch(`/restaurants/${o.resto}/hygiene${chemin}`, Object.assign({headers:o.entetes()}, opt||{}));
  const post = (chemin, corps) => api(chemin, {method:'POST', headers:o.entetes(), body:JSON.stringify(corps||{})});
  let etat = null, photo = null;

  async function charger(){
    const r = await api('/aujourdhui'); if(!r.ok){ el.innerHTML = `<div class="liv-sub">${t('erreur')} ${r.status}</div>`; return; }
    etat = await r.json();
    const lots = ((await (await api('/lots')).json()).lots || []).filter(l=>l.statut==='en_stock'||l.statut==='ouvert');
    let appareilsCfg = [], tachesCfg = [];
    if(o.patron){ appareilsCfg = (await (await api('/appareils')).json()).appareils||[]; tachesCfg = (await (await api('/taches')).json()).taches||[]; }
    dessiner(lots, appareilsCfg, tachesCfg);
  }

  function dessiner(lots, appareilsCfg, tachesCfg){
    const carte = (titre, corps) => `<div class="conv" style="max-width:760px;margin-bottom:14px"><h3 style="margin-top:0">${titre}</h3>${corps}</div>`;
    const al = etat.alertes.length ? etat.alertes.map(a=>`<div style="color:#f87171;margin:3px 0">⚠ ${esc(a)}</div>`).join('') : `<div class="liv-sub">${t('aucune_alerte')}</div>`;
    const temp = etat.appareils.map(a=>{
      const d = a.dernier; const st = !d ? t('jamais') : d.conforme ? `${d.valeur} °C · ${t('ok')}` : `<b style="color:#f87171">${d.valeur} °C · ${t('hors')}</b>`;
      return `<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:6px 0;${a.du?'':'opacity:.85'}">
        <b style="min-width:140px">${esc(a.nom)}</b><span class="liv-sub">(${a.temp_min} → ${a.temp_max} °C)</span>
        <span style="flex:1">${st}${a.du?` <span style="color:#fbbf24">· ${t('retard')}</span>`:''}</span>
        <input class="champ" data-rel="${a.id}" type="number" step="0.1" placeholder="${t('valeur')}" style="width:90px;margin:0">
        <button class="btn or" data-rel-ok="${a.id}">${t('relever')}</button></div>`; }).join('') || `<div class="liv-sub">${t('vide')}</div>`;
    const net = etat.taches.map(x=>`<div style="display:flex;gap:8px;align-items:center;margin:6px 0">
        <span style="flex:1">${esc(x.nom)} <span class="liv-sub">${esc(x.zone)} · ${t(x.frequence)}</span>${x.due?` <span style="color:#fbbf24">· ${t('du')}</span>`:''}</span>
        <button class="btn ${x.due?'or':''}" data-net="${x.id}">✔ ${t('fait')}</button></div>`).join('') || `<div class="liv-sub">${t('vide')}</div>`;
    const jr = new Date().toISOString().slice(0,10);
    const lignesLots = lots.map(l=>{
      const eff = l.dlc_ouverture || l.dlc || ''; const etatDlc = !eff ? '' : eff < jr ? `<b style="color:#f87171">${t('perime')}</b>` : '';
      return `<div style="border-top:1px solid var(--bord);padding:6px 0;display:flex;gap:6px;align-items:center;flex-wrap:wrap">
        <span style="flex:1"><b>${esc(l.produit)}</b> <span class="liv-sub">${esc(l.fournisseur)} · lot ${esc(l.numero_lot||'—')} · ${esc(l.origine)}${l.lu_par_ia?' · '+t('lu_ia'):''}</span><br>
        <span class="liv-sub">${t('dlc')} ${esc(eff||'—')} · ${t(l.statut)}</span> ${etatDlc}</span>
        ${l.statut==='en_stock'?`<button class="btn" data-ouv="${l.id}">${t('ouvrir')}</button>`:''}
        <button class="btn" data-eti="${l.id}">${t('etiquette')}</button>
        <button class="btn" data-clo="${l.id}|consomme">${t('consomme')}</button><button class="btn danger" data-clo="${l.id}|jete">${t('jete')}</button></div>`; }).join('');
    const champ = (id, lib, type='text', extra='') => `<div><label class="liv-sub">${t(lib)}</label><input class="champ" id="hl-${id}" type="${type}" ${extra} style="margin:2px 0"></div>`;
    const formLot = `<div class="ligne-form">${champ('produit','produit')}${champ('fournisseur','fournisseur')}${champ('numero','numero')}${champ('origine','origine')}${champ('dlc','dlc','date')}${champ('qte','qte')}${champ('jours','jours','number','min="0" max="365"')}</div>
      <div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap"><label class="btn" style="cursor:pointer">${t('photo')}<input id="hl-photo" type="file" accept="image/*" capture="environment" style="display:none"></label>
      <button class="btn or" id="hl-ok">${t('ajouter')}</button><span id="hl-msg" class="liv-sub"></span></div>`;
    let reglages = '';
    if(o.patron){
      const opts = (liste) => liste.map(x=>`<option value="${x}">${t(x)}</option>`).join('');
      reglages = carte(t('reglages'),
        `<h4>${t('appareil')}</h4><div class="ligne-form"><div><label class="liv-sub">${t('nom')}</label><input class="champ" id="ha-nom" style="margin:2px 0"></div>
         <div><label class="liv-sub">${t('type')}</label><select class="champ" id="ha-type" style="margin:2px 0">${opts(['frigo','congelateur','chaud','autre'])}</select></div>
         <div><label class="liv-sub">${t('tmin')}</label><input class="champ" id="ha-min" type="number" step="0.5" style="margin:2px 0"></div>
         <div><label class="liv-sub">${t('tmax')}</label><input class="champ" id="ha-max" type="number" step="0.5" style="margin:2px 0"></div>
         <div><label class="liv-sub">${t('freq')}</label><input class="champ" id="ha-freq" type="number" value="12" style="margin:2px 0"></div></div>
         <button class="btn or" id="ha-ok" style="margin:6px 0">+</button>`
        + appareilsCfg.map(a=>`<div style="display:flex;gap:8px;margin:3px 0"><span style="flex:1">${esc(a.nom)} <span class="liv-sub">${t(a.type)} · ${a.temp_min}→${a.temp_max} °C · ${a.frequence_h} h</span></span><button class="btn danger" data-ha-del="${a.id}">${t('suppr')}</button></div>`).join('')
        + `<h4>${t('tache')}</h4><div class="ligne-form"><div><label class="liv-sub">${t('nom')}</label><input class="champ" id="ht-nom" style="margin:2px 0"></div>
         <div><label class="liv-sub">${t('zone')}</label><input class="champ" id="ht-zone" style="margin:2px 0"></div>
         <div><label class="liv-sub">${t('frequence')}</label><select class="champ" id="ht-freq" style="margin:2px 0">${opts(['quotidien','hebdo','mensuel'])}</select></div></div>
         <button class="btn or" id="ht-ok" style="margin:6px 0">+</button>`
        + tachesCfg.map(x=>`<div style="display:flex;gap:8px;margin:3px 0"><span style="flex:1">${esc(x.nom)} <span class="liv-sub">${esc(x.zone)} · ${t(x.frequence)}</span></span><button class="btn danger" data-ht-del="${x.id}">${t('suppr')}</button></div>`).join(''))
        + carte(t('dossier'), `<div class="liv-sub">${t('aide_dossier')}</div><div style="display:flex;gap:8px;align-items:end;flex-wrap:wrap;margin-top:8px">
          <div><label class="liv-sub">${t('du_lbl')}</label><input class="champ" id="hx-du" type="date" style="margin:2px 0"></div>
          <div><label class="liv-sub">${t('au_lbl')}</label><input class="champ" id="hx-au" type="date" style="margin:2px 0"></div>
          <button class="btn or" id="hx-csv">${t('csv')}</button><button class="btn" id="hx-html">${t('imprimer')}</button></div>`);
    }
    el.innerHTML = `<h2>${t('titre')}</h2><div class="liv-sub" style="margin-bottom:10px;max-width:760px">${t('avertissement')}</div>`
      + carte('⚠ '+t('alertes'), al) + carte('🌡 '+t('temp'), temp) + carte('🧽 '+t('net'), net)
      + carte('📦 '+t('lots'), formLot + '<div style="margin-top:10px">'+lignesLots+'</div>') + reglages;
    brancher(lots);
  }

  function brancher(lots){
    const par = () => (typeof o.par === 'function' ? o.par() : (o.par||''));
    el.querySelectorAll('[data-rel-ok]').forEach(b=> b.onclick = async ()=>{
      const id = b.dataset.relOk, v = el.querySelector(`[data-rel="${id}"]`).value; if(v==='') return;
      let r = await post('/releves', {appareil_id:id, valeur:parseFloat(v), par:par()});
      if(r.ok){ const rel = await r.json();
        if(!rel.conforme){ const a = prompt(t('action_q'), ''); if(a){ await post('/releves', {appareil_id:id, valeur:parseFloat(v), par:par(), action_corrective:a}); } } }
      charger(); });
    el.querySelectorAll('[data-net]').forEach(b=> b.onclick = async ()=>{ await post('/nettoyages', {tache_id:b.dataset.net, par:par()}); charger(); });
    el.querySelectorAll('[data-ouv]').forEach(b=> b.onclick = async ()=>{
      const l = lots.find(x=>x.id===b.dataset.ouv); let j = l.jours_apres_ouverture;
      if(j==null){ const v = prompt(t('jours'), '3'); if(v===null) return; j = parseInt(v,10); if(isNaN(j)) return; }
      await post(`/lots/${b.dataset.ouv}/ouvrir`, {jours_apres_ouverture:j}); charger(); });
    el.querySelectorAll('[data-clo]').forEach(b=> b.onclick = async ()=>{ const [id, st] = b.dataset.clo.split('|'); await post(`/lots/${id}/cloturer`, {statut:st}); charger(); });
    el.querySelectorAll('[data-eti]').forEach(b=> b.onclick = ()=> etiquette(lots.find(x=>x.id===b.dataset.eti)));
    const fi = el.querySelector('#hl-photo');
    if(fi) fi.onchange = async ()=>{
      const f = fi.files[0]; if(!f) return; const msg = el.querySelector('#hl-msg'); msg.textContent = '…';
      const b64 = await new Promise(res=>{ const fr = new FileReader(); fr.onload = ()=>res(fr.result); fr.readAsDataURL(f); });
      const r = await post('/lots/lire-etiquette', {contenu_base64:b64, nom_fichier:f.name}); const d = await r.json().catch(()=>({}));
      msg.textContent = d.note || '';
      if(d.propose){ photo = true; const p = d.propose;
        [['produit',p.produit],['fournisseur',p.fournisseur],['numero',p.numero_lot],['origine',p.origine],['dlc',p.dlc||'']].forEach(([k,v])=>{ el.querySelector('#hl-'+k).value = v||''; });
        msg.textContent = t('ia_verif'); } };
    const ok = el.querySelector('#hl-ok');
    if(ok) ok.onclick = async ()=>{
      const g = k => el.querySelector('#hl-'+k).value.trim();
      const r = await post('/lots', {produit:g('produit'), fournisseur:g('fournisseur'), numero_lot:g('numero'), origine:g('origine'),
        dlc:g('dlc')||null, quantite:g('qte'), jours_apres_ouverture:g('jours')===''?null:parseInt(g('jours'),10), par:par(), lu_par_ia:!!photo});
      photo = null; if(r.ok) charger(); else el.querySelector('#hl-msg').textContent = t('erreur'); };
    if(!o.patron) return;
    const g = id => el.querySelector(id);
    g('#ha-ok').onclick = async ()=>{
      const c = {nom:g('#ha-nom').value.trim(), type:g('#ha-type').value, frequence_h:parseInt(g('#ha-freq').value)||12};
      if(g('#ha-min').value!=='') c.temp_min = parseFloat(g('#ha-min').value); if(g('#ha-max').value!=='') c.temp_max = parseFloat(g('#ha-max').value);
      if((await post('/appareils', c)).ok) charger(); };
    g('#ht-ok').onclick = async ()=>{ if((await post('/taches', {nom:g('#ht-nom').value.trim(), zone:g('#ht-zone').value.trim(), frequence:g('#ht-freq').value})).ok) charger(); };
    el.querySelectorAll('[data-ha-del]').forEach(b=> b.onclick = async ()=>{ await api('/appareils/'+b.dataset.haDel, {method:'DELETE', headers:o.entetes()}); charger(); });
    el.querySelectorAll('[data-ht-del]').forEach(b=> b.onclick = async ()=>{ await api('/taches/'+b.dataset.htDel, {method:'DELETE', headers:o.entetes()}); charger(); });
    const qs = () => `?du=${g('#hx-du').value}&au=${g('#hx-au').value}`;
    g('#hx-csv').onclick = async ()=>{ const r = await api('/export'+qs()+'&format=csv'); if(!r.ok) return;
      const a = document.createElement('a'); a.href = URL.createObjectURL(await r.blob()); a.download = 'dossier-hygiene.csv'; a.click(); };
    g('#hx-html').onclick = async ()=>{ const r = await api('/export'+qs()+'&format=html'); if(!r.ok) return;
      const w = window.open('', '_blank'); w.document.write(await r.text()); w.document.close(); };
  }

  function etiquette(l){
    const eff = l.dlc_ouverture || l.dlc || '—';
    const w = window.open('', '_blank', 'width=420,height=360'); if(!w) return;
    w.document.write(`<!doctype html><meta charset="utf-8"><title>Étiquette</title><style>body{font:14px sans-serif;margin:0}.e{width:8cm;border:2px solid #000;padding:8px;margin:8px}
      h1{font-size:18px;margin:0 0 6px}.d{font-size:20px;font-weight:700}@media print{button{display:none}}</style><button onclick="print()">Imprimer</button>
      <div class="e"><h1>${esc(l.produit)}</h1><div>Lot : ${esc(l.numero_lot||'—')} · ${esc(l.origine)}</div><div>Fournisseur : ${esc(l.fournisseur||'—')}</div>
      <div>Reçu le : ${esc((l.recu_le||'').slice(0,10))}${l.ouvert_le?' · Ouvert le : '+esc(l.ouvert_le):''}</div><div class="d">DLC : ${esc(eff)}</div></div>`);
    w.document.close();
  }
  charger();
}
window.HygieneUI = {monter};
})();
