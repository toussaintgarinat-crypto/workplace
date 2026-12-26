// S292 — l'écran de jeu, chargé par client.html (mêmes globales : code, lang, jeton, convives).
// La carte et la commande restent utilisables : le jeu est un panneau qu'on ouvre et ferme.
(() => {
  const TXT = {
    fr:{ en_cours:"Soirée en cours", jouer:"Jouer", voir:"Voir le classement", fermer:"Retour à la carte",
      prenom:"Prénom ou surnom", visible:"Ce nom sera visible de toute la salle.", rejoindre:"Rejoindre",
      attente:"La soirée va commencer…", equipe:"Vous jouez en équipe", note:"Réponse enregistrée, modifiable jusqu'à la fermeture.",
      ferme:"Réponses fermées", juste:"Bravo !", rate:"Raté", sans:"Pas de réponse", suite:"Question suivante dans un instant…",
      fin:"Classement final", table:"Table", points:"Points", erreur:"Impossible d'envoyer. Réessayez." },
    en:{ en_cours:"Theme night on", jouer:"Play", voir:"See the ranking", fermer:"Back to the menu",
      prenom:"First name or nickname", visible:"This name will be visible to the whole room.", rejoindre:"Join",
      attente:"The game is about to start…", equipe:"You play as a team", note:"Answer saved, you can change it until it closes.",
      ferme:"Answers closed", juste:"Well done!", rate:"Missed", sans:"No answer", suite:"Next question in a moment…",
      fin:"Final ranking", table:"Table", points:"Points", erreur:"Could not send. Try again." } };
  const T = k => (TXT[lang] || TXT.fr)[k];
  let s = null, ouvert = false, message = '';

  const style = document.createElement('style');
  style.textContent = `
    #soiree-bandeau{display:flex;gap:10px;align-items:center;justify-content:space-between;margin-top:8px;padding:10px 12px;border:1px solid var(--accent);border-radius:12px}
    #soiree-panneau{position:fixed;inset:0;z-index:40;background:var(--bg);overflow:auto;padding:18px 18px 40px}
    #soiree-panneau h2{margin:6px 0 4px;font-size:1.2rem}
    #soiree-panneau button,#soiree-bandeau button{font:inherit;border-radius:12px;border:1px solid var(--bord);background:var(--carte);color:var(--texte);padding:10px 14px;cursor:pointer}
    #soiree-panneau .choix{display:block;width:100%;text-align:left;margin-top:10px;padding:16px;font-size:1.05rem}
    #soiree-panneau .choix.pris{border-color:var(--accent);border-width:2px}
    #soiree-panneau .choix.bon{background:var(--ok);color:#0f1420}
    #soiree-panneau .choix.faux{background:#ef4444;color:#fff}
    #soiree-panneau input{width:100%;padding:12px;border-radius:12px;border:1px solid var(--bord);background:var(--carte);color:var(--texte);font:inherit;margin:8px 0}
    #soiree-panneau ol{list-style:none;padding:0}
    #soiree-panneau li{display:flex;justify-content:space-between;gap:10px;padding:8px 4px;border-bottom:1px solid var(--bord)}
    #soiree-panneau li.moi{color:var(--accent);font-weight:700}`;
  document.head.appendChild(style);
  const bandeau = Object.assign(document.createElement('div'), {id:'soiree-bandeau', hidden:true});
  const panneau = Object.assign(document.createElement('div'), {id:'soiree-panneau', hidden:true});
  bandeau.style.display = 'none'; panneau.style.display = 'none';
  document.querySelector('header').appendChild(bandeau);
  document.body.appendChild(panneau);

  const cle = () => 'soiree_joueur_' + (s ? s.id : '');
  const joueur = () => localStorage.getItem(cle()) || '';
  function tetes(){ const h = entetes(true); if(joueur()) h['X-Joueur'] = joueur(); return h; }

  async function charger(){
    let r;
    try{
      r = await (await fetch(`/t/${code}/soiree`, {headers:s ? tetes() : {}})).json();
      const nouvelle = r.soiree && (!s || s.id !== r.soiree.id);
      s = r.soiree;
      // Le jeton dépend de l'id : première lecture d'une soirée → on relit avec lui.
      if(nouvelle && joueur()) s = (await (await fetch(`/t/${code}/soiree`, {headers:tetes()})).json()).soiree;
    }catch(e){ return; }
    rendre();
  }

  async function envoyer(chemin, corps){
    document.activeElement?.blur();        // iPhone : toucher un bouton ne retire pas le focus du champ
    message = '';
    try{
      const r = await fetch(`/t/${code}/soiree/${chemin}`, {method:'POST', headers:tetes(), body:JSON.stringify(corps)});
      const d = await r.json().catch(() => ({}));
      if(r.ok){ if(d.joueur) localStorage.setItem(cle(), d.joueur); }
      else{ if(r.status === 401) localStorage.removeItem(cle()); message = typeof d.detail === 'string' ? d.detail : T('erreur'); }
    }catch(e){ message = T('erreur'); }
    await charger();
  }

  const liste = () => !s.classement.length ? '' : `<ol>${s.classement.map(x =>
    `<li class="${x.moi ? 'moi' : ''}"><span>${x.rang}. ${esc(x.nom)}${s.mode === 'individuel' ? ` <small>· ${T('table')} ${esc(x.table_numero)}</small>` : ''}</span><b>${x.score}</b></li>`).join('')}</ol>`;

  function corps(){
    const finie = s.statut === 'terminee';
    if(finie) return `<h2>${T('fin')}</h2>${liste()}`;
    if(s.mode === 'individuel' && !s.moi.rejoint){
      const nom = document.getElementById('soiree-nom')?.value ?? convives[0] ?? '';
      return `<input id="soiree-nom" maxlength="30" placeholder="${T('prenom')}" value="${esc(nom)}">
        <p class="sous">${T('visible')}</p><button id="soiree-rejoindre">${T('rejoindre')}</button>`;
    }
    const qui = s.mode === 'table' ? `<div class="sous">${T('equipe')} « ${esc(s.moi.nom)} »</div>` : `<div class="sous">${esc(s.moi.nom)}</div>`;
    const points = s.moi.score === null ? '' : `<div class="sous">${T('points')} : ${s.moi.score}</div>`;
    if(!s.question) return `${qui}<p>${T('attente')}</p>`;
    const revele = s.phase === 'revelee';
    const boutons = s.question.choix.map((c, i) => {
      const classes = ['choix', s.moi.choix === i ? 'pris' : '',
        revele && i === s.bonne ? 'bon' : '', revele && s.moi.choix === i && i !== s.bonne ? 'faux' : ''].join(' ');
      return `<button class="${classes}" data-choix="${i}" ${revele ? 'disabled' : ''}>${esc(c)}</button>`;
    }).join('');
    const bilan = revele
      ? `<p><b>${s.moi.choix === null ? T('sans') : s.moi.choix === s.bonne ? T('juste') : T('rate')}</b> — ${T('suite')}</p>${liste()}`
      : s.moi.choix !== null ? `<p class="sous">${T('note')}</p>` : '';
    return `${qui}${points}<h2>${s.question_no}/${s.total} · ${esc(s.question.texte)}</h2>${boutons}${bilan}`;
  }

  function rendre(){
    if(!s){ ouvert = false; bandeau.style.display = panneau.style.display = 'none'; return; }
    bandeau.hidden = false; bandeau.style.display = 'flex';
    bandeau.innerHTML = `<span>🎉 ${T('en_cours')} : <b>${esc(s.titre)}</b></span><button>${s.statut === 'terminee' ? T('voir') : T('jouer')}</button>`;
    bandeau.querySelector('button').onclick = () => { ouvert = true; rendre(); };
    panneau.hidden = !ouvert; panneau.style.display = ouvert ? 'block' : 'none';
    if(!ouvert) return;
    const saisie = document.activeElement?.id === 'soiree-nom';
    if(saisie) return;                       // ne pas réécrire le champ pendant qu'on tape
    panneau.innerHTML = `<button id="soiree-fermer">← ${T('fermer')}</button><h2>🎉 ${esc(s.titre)}</h2>
      ${message ? `<p style="color:var(--attente)">${esc(message)}</p>` : ''}${corps()}`;
    panneau.querySelector('#soiree-fermer').onclick = () => { ouvert = false; message = ''; rendre(); };
    const rj = panneau.querySelector('#soiree-rejoindre');
    if(rj) rj.onclick = () => envoyer('rejoindre', {nom:panneau.querySelector('#soiree-nom').value});
    panneau.querySelectorAll('[data-choix]').forEach(b => b.onclick = () =>
      envoyer('repondre', {question_no:s.question_no, choix:+b.dataset.choix}));
  }

  window.soireeCharger = charger;
  document.querySelectorAll('.lang button').forEach(b => b.addEventListener('click', () => setTimeout(rendre, 0)));
  charger();
  setInterval(charger, 10000);
})();
