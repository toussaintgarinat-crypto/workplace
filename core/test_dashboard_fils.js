// S287 — ce qui arrive en retard d'un fil quitté ne doit jamais entrer dans le fil affiché.
// Exécute les vraies fonctions de dashboard.html contre un DOM factice : `node test_dashboard_fils.js`.
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const PAGE = fs.readFileSync(path.join(__dirname, 'dashboard.html'), 'utf8');

function fonction(nom) {
  const m = new RegExp('^(async )?function ' + nom + '\\(', 'm').exec(PAGE);
  if (!m) return '';
  const fin = PAGE.indexOf('\n}\n', m.index);
  return PAGE.slice(m.index, fin + 3);
}

function banc() {
  const element = () => ({
    value: '', textContent: '', innerHTML: '', className: '', hidden: false, style: {},
    classList: { add() {}, remove() {}, contains: () => false }, appendChild() {}, remove() {}, focus() {},
    querySelector: () => element(), setAttribute() {},
  });
  const elements = {}, bulles = [], envois = [], attentes = [], voix = [];
  const rien = () => {};
  const ctx = {
    console, JSON, Math, Date, Promise, encodeURIComponent, AbortController, TextDecoder, TextEncoder,
    Event: class { preventDefault() {} }, FormData: class { append() {} }, FileReader: class {},
    document: {
      getElementById: id => elements[id] || (elements[id] = element()), createElement: element,
      querySelector: () => element(), querySelectorAll: () => [], body: { contains: () => false },
    },
    fetch: (url, opts) => new Promise(resolve => {
      if (url === '/assistant/chat') envois.push(JSON.parse(opts.body));
      attentes.push({ url, resolve });
    }),
    ajouterBulle: (role, texte) => {
      const b = { role, _t: texte, get textContent() { return this._t; }, set textContent(v) { this._t = v; } };
      bulles.push(b); return b;
    },
    majEnteteConversation: rien, rendreConversations: rien, chatEcho: rien, traceOutil: rien, traceResultat: rien,
    traceInterrompue: rien, ajouterOutil: rien, ajouterImage: rien, ajouterActions: rien, afficherClassement: rien,
    chargerLivraisons: async () => {}, chargerDossiers: async () => {}, chargerConversations: async () => {},
    arreterMicro: () => { voix.push('micro'); ctx.MICRO_ACTIF = false; },
  };
  vm.createContext(ctx);
  vm.runInContext(`var CONV_ID = null, CONV_SURFACE = 'web', CONV_PROJET = null, CONV_ENTREPRISE = null,
    FILTRE_PROJET = null, CHAT_HIST = [], TOUR_ABORT = null, CIBLE_BRIQUE = null, CAPTURE_CIBLE = null,
    MICRO_ACTIF = false, LECTURE_VOCALE = false, VUE_FIL = 0, FIL_EN_CHARGE = false,
    VOIX = { stop() {}, parler() {} },
    ENTREPRISES = [{ id: 'A', nom: 'A' }, { id: 'B', nom: 'B' }];`, ctx);
  vm.runInContext(['quitterFil', 'nouvelleConversation', 'ouvrirConversation', 'envoyerMessage', 'deposerFichier']
    .map(fonction).join('\n'), ctx);

  const tic = () => new Promise(r => setImmediate(r));
  const ecrire = texte => { ctx.document.getElementById('chat-input').value = texte; return ctx.envoyerMessage(new ctx.Event()); };
  const basculer = id => { ctx.CONV_ENTREPRISE = ctx.ENTREPRISES.find(e => e.id === id) || null; ctx.nouvelleConversation(); };
  const prendre = url => attentes.splice(attentes.findIndex(a => a.url.startsWith(url)), 1)[0];
  const flux = (...evenements) => {
    const morceaux = evenements.map(e => new TextEncoder().encode('data: ' + JSON.stringify(e) + '\n\n'));
    const etat = { lus: 0 };
    etat.reponse = { ok: true, body: { getReader: () => ({ read: async () =>
      etat.lus < morceaux.length ? { value: morceaux[etat.lus++], done: false } : { done: true } }) } };
    return etat;
  };
  return { ctx, bulles, envois, voix, tic, ecrire, basculer, prendre, flux, elements,
           ecran: () => bulles.map(b => b.textContent).join('|') };
}

const cas = {
  async 'réponse en cours puis changement d’entreprise'() {
    const b = banc();
    b.basculer('A'); b.ecrire('mon chiffre'); await b.tic();
    b.basculer('B');
    const depuis = b.bulles.length;
    const f = b.flux({ type: 'texte', contenu: 'SECRET-A' }, { type: 'fin' });
    b.prendre('/assistant/chat').resolve(f.reponse); await b.tic();
    assert.strictEqual(f.lus, 2, 'le flux de A est lu jusqu’au bout (le tour se termine dans A)');
    assert.ok(!b.bulles.slice(depuis).some(x => String(x.textContent).includes('SECRET-A')), 'rien de A à l’écran de B');
    b.ecrire('bonjour'); await b.tic();
    assert.strictEqual(b.envois[1].entreprise, 'B');
    assert.ok(!JSON.stringify(b.envois[1]).includes('SECRET-A'), 'rien de A dans l’historique de B');
  },
  async 'deux fils ouverts, réponses dans le désordre'() {
    const b = banc();
    b.ctx.ouvrirConversation({ fil: 'web:a', venture_id: 'A' });
    b.ctx.ouvrirConversation({ fil: 'web:b', venture_id: 'B' });
    const rep = c => ({ json: async () => ({ messages: [{ role: 'user', content: c }] }) });
    b.prendre('/assistant/conversations?fil=web%3Ab').resolve(rep('PROPRE-B')); await b.tic();
    b.prendre('/assistant/conversations?fil=web%3Aa').resolve(rep('SECRET-A')); await b.tic();
    b.ecrire('suite'); await b.tic();
    assert.deepStrictEqual(b.envois[0].messages.map(m => m.content), ['PROPRE-B', 'suite']);
    assert.strictEqual(b.envois[0].entreprise, 'B');
  },
  async 'envoi pendant le chargement d’un fil : attendu'() {
    const b = banc();
    b.basculer('A'); b.ecrire('SECRET-A'); await b.tic();
    b.ctx.ouvrirConversation({ fil: 'web:b', venture_id: 'B' });
    b.ecrire('trop tôt'); await b.tic();
    assert.strictEqual(b.envois.length, 1, 'rien ne part avant que le fil soit chargé');
    assert.strictEqual(b.elements['chat-input'].value, 'trop tôt', 'le texte tapé reste');
  },
  async 'fichier déposé en Général puis entrée dans une entreprise'() {
    const b = banc();
    b.ctx.deposerFichier({ name: 'x.pdf', type: 'application/pdf' }); await b.tic();
    b.basculer('A');
    b.prendre('/assistant/document').resolve({ ok: true, json: async () => ({ nom: 'x', texte_extrait: 'GENERAL' }) });
    await b.tic();
    assert.strictEqual(b.envois.length, 0);
    assert.strictEqual(b.ctx.CHAT_HIST.length, 0);
  },
  async 'ouvrir un fil coupe la voix'() {
    const b = banc();
    b.ctx.MICRO_ACTIF = true;
    b.ctx.ouvrirConversation({ fil: 'web:a', venture_id: 'A' });
    assert.ok(b.voix.includes('micro'));
  },
};

(async () => {
  let echecs = 0;
  for (const [nom, essai] of Object.entries(cas)) {
    try { await essai(); console.log('ok   ' + nom); }
    catch (e) { echecs++; console.log('ÉCHEC ' + nom + ' — ' + e.message.split('\n')[0]); }
  }
  process.exit(echecs ? 1 : 0);
})();
