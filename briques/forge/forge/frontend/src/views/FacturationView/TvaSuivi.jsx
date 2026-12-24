import { useState, useEffect, useCallback } from 'react'
import { req, post, eur, aujourdhui, jourFr } from './api'
import styles from './Facturation.module.css'

const ETATS = {
  FRANCHISE_BASE: ['Franchise en base', '#10b981'],
  ALERTE_SEUIL: ['Alerte seuil', '#f59e0b'],
  TRANSITION_MANUELLE: ['TVA à confirmer', '#ef4444'],
  ASSUJETTI_TVA: ['Assujetti à la TVA', '#6366f1'],
}
const ALERTES = { base_80: '80 % du seuil de base', base_90: '90 % du seuil de base', base_100: 'seuil de base atteint', majore: 'seuil majoré dépassé' }
const CASES = {
  demande_sie: 'Numéro de TVA demandé au SIE via impots.gouv.fr (option ou seuil franchi)',
  numero_recu: 'Numéro de TVA reçu',
  date_verifiee: "Date d'effet vérifiée",
  rectifications_relues: 'Factures à rectifier relues',
}
const REGLAGE = { forme: 'micro', formeDepuis: '', debutActivite: '', nature: 'services', rattachement: 'BNC', optionDemandee: false }

function Jauge({ libelle, cumul, base, majore }) {
  const pct = base ? (cumul / base) * 100 : 0
  return (
    <div>
      <div className={styles.jaugeTexte}>
        <span>{libelle} {eur(cumul)} / {eur(base)}</span>
        <span>{Math.floor(pct)} % · majoré {eur(majore)}</span>
      </div>
      <div className={styles.jauge}>
        <div style={{ width: `${Math.min(pct, 100)}%`, background: pct >= 100 ? '#ef4444' : pct >= 80 ? '#f59e0b' : '#10b981' }} />
      </div>
    </div>
  )
}

export default function TvaSuivi({ structures, ventureId, onVenture, version }) {
  const [suivi, setSuivi] = useState(null)
  const [erreur, setErreur] = useState('')
  const [panneau, setPanneau] = useState('') // reglage | simuler | bascule | journal
  const [reglage, setReglage] = useState(REGLAGE)
  const [simu, setSimu] = useState({ montantHt: '', jour: aujourdhui() })
  const [resultat, setResultat] = useState(null)
  const [bascule, setBascule] = useState({ numeroTva: '', dateEffet: '', checklist: {}, confirmation: false })
  const [journal, setJournal] = useState([])
  const [recettes, setRecettes] = useState([])
  const [recette, setRecette] = useState({ jour: aujourdhui(), montantTtc: '', nature: '', note: '' })

  const charger = useCallback(async () => {
    setSuivi(null)
    setErreur('')
    if (!ventureId) return
    try { setSuivi(await req(`/api/tva/suivi?ventureId=${ventureId}`)) } catch (e) { setErreur(e.message) }
  }, [ventureId])

  useEffect(() => { charger() }, [charger, version])
  useEffect(() => { setPanneau(''); setResultat(null) }, [ventureId])

  async function agir(action) {
    setErreur('')
    try { await action() } catch (e) { setErreur(e.message) }
  }

  const r = suivi?.reglage
  const ouvrirReglage = () => {
    setReglage(r ? { ...REGLAGE, ...r, formeDepuis: r.formeDepuis ?? '' } : REGLAGE)
    setPanneau('reglage')
  }
  const enregistrer = e => {
    e.preventDefault()
    agir(async () => {
      await req('/api/tva/reglage', { method: 'PUT', body: JSON.stringify({ ...reglage, ventureId, formeDepuis: reglage.formeDepuis || null }) })
      setPanneau('')
      await charger()
    })
  }
  const simuler = e => {
    e.preventDefault()
    agir(async () => setResultat(await post('/api/tva/simuler', { ventureId, montantHt: +simu.montantHt, jour: simu.jour })))
  }
  const basculer = e => {
    e.preventDefault()
    agir(async () => {
      await post('/api/tva/bascule', { ...bascule, ventureId })
      setPanneau('')
      await charger()
    })
  }
  const retour = () => {
    if (!confirm('Revenir à la franchise en base de TVA ?')) return
    agir(async () => { await post('/api/tva/retour-franchise', { ventureId, confirmation: true }); await charger() })
  }
  const voirJournal = () => agir(async () => {
    setJournal((await req(`/api/tva/journal?ventureId=${ventureId}`)).items)
    setPanneau('journal')
  })

  const lireRecettes = async () => setRecettes((await req(`/api/tva/encaissements?ventureId=${ventureId}`)).items)
  const voirRecettes = () => agir(async () => { await lireRecettes(); setPanneau('recettes') })
  const ajouterRecette = e => {
    e.preventDefault()
    agir(async () => {
      await post('/api/tva/encaissements', { ...recette, ventureId, montantTtc: +recette.montantTtc, nature: recette.nature || null })
      setRecette({ ...recette, montantTtc: '', note: '' })
      await lireRecettes()
      await charger()
    })
  }
  const oterRecette = id => {
    if (!confirm('Supprimer cette recette ?')) return
    agir(async () => { await req(`/api/tva/encaissements/${id}`, { method: 'DELETE' }); await lireRecettes(); await charger() })
  }

  if (!structures.length) return null
  const [libelleEtat, couleur] = ETATS[suivi?.etat] ?? ['', '#6b7280']
  const jours = r && r.debutActivite?.startsWith(`${suivi.annee}-`)
    ? Math.round((Date.UTC(suivi.annee, 11, 31) - Date.parse(r.debutActivite)) / 86400000) + 1 : null

  return (
    <section className={styles.tva}>
      <div className={styles.tvaTete}>
        <strong>TVA</strong>
        <select className={styles.input} style={{ width: 220 }} value={ventureId} onChange={e => onVenture(e.target.value)}>
          <option value="">Choisir une société</option>
          {structures.map(v => <option key={v.id} value={v.id}>{v.nom}</option>)}
        </select>
        {suivi?.actif && <span className={styles.badge} style={{ background: couleur + '22', color: couleur }}>{libelleEtat}</span>}
        {suivi?.actif && <span className={styles.clientMeta}>{suivi.annee}{jours ? ` (${jours} j)` : ''}</span>}
        <div className={styles.tabs}>
          {suivi && !suivi.actif && <button className={styles.btnSecondary} onClick={ouvrirReglage}>Activer le suivi</button>}
          {suivi?.actif && <>
            <button className={styles.btnSecondary} onClick={() => setPanneau('simuler')}>Simuler</button>
            {suivi.etat !== 'ASSUJETTI_TVA'
              ? <button className={styles.btnSecondary} onClick={() => setPanneau('bascule')}>Passer à la TVA</button>
              : <button className={styles.btnGhost} onClick={retour}>Revenir à la franchise</button>}
            <button className={styles.btnGhost} onClick={voirRecettes}>Recettes</button>
            <button className={styles.btnGhost} onClick={ouvrirReglage}>Réglages</button>
            <button className={styles.btnGhost} onClick={voirJournal}>Journal</button>
          </>}
          {panneau && <button className={styles.close} onClick={() => setPanneau('')}>✕</button>}
        </div>
      </div>

      {erreur && <div className={styles.erreur}>{erreur}</div>}

      {suivi?.actif && <>
        {r.nature !== 'ventes' && <Jauge libelle="Services" cumul={suivi.cumul_services} base={suivi.seuils.base_services} majore={suivi.seuils.majore_services} />}
        {r.nature !== 'services' && <Jauge libelle={r.nature === 'mixte' ? 'Total' : 'Ventes'} cumul={suivi.cumul} base={suivi.seuils.base_ventes} majore={suivi.seuils.majore_ventes} />}
        {!suivi.seuils_verifies && <div className={styles.clientMeta}>⚠ Seuils {suivi.annee} à vérifier : la dernière valeur connue est utilisée.</div>}
        {suivi.alertes.length > 0 && <div className={styles.avert}>⚠ {suivi.alertes.map(a => ALERTES[a]).join(' · ')}</div>}
        {suivi.date_tva_due && suivi.etat !== 'ASSUJETTI_TVA' && <div className={styles.erreur}>TVA due à partir du {jourFr(suivi.date_tva_due)}.</div>}
        {suivi.factures_a_rectifier.length > 0 && <div className={styles.erreur}>Émises sans TVA alors qu'elle était due : {suivi.factures_a_rectifier.map(f => f.numero).join(', ')} (rectification à faire à la main).</div>}
        {suivi.factures_a_risque.length > 0 && <div className={styles.avert}>Brouillons qui feraient franchir un seuil une fois payés : {suivi.factures_a_risque.map(f => f.numero).join(', ')}</div>}
      </>}

      {panneau === 'reglage' && (
        <form onSubmit={enregistrer} className={styles.panneau}>
          <label>Début d'activité<input className={styles.input} type="date" required value={reglage.debutActivite} onChange={e => setReglage({ ...reglage, debutActivite: e.target.value })} /></label>
          <label>Forme<select className={styles.input} value={reglage.forme} onChange={e => setReglage({ ...reglage, forme: e.target.value })}>
            <option value="micro">Micro-entreprise</option><option value="ei_reel">EI au réel</option><option value="societe">Société</option>
          </select></label>
          <label>Depuis le<input className={styles.input} type="date" value={reglage.formeDepuis} onChange={e => setReglage({ ...reglage, formeDepuis: e.target.value })} /></label>
          <label>Activité<select className={styles.input} value={reglage.nature} onChange={e => setReglage({ ...reglage, nature: e.target.value })}>
            <option value="services">Services</option><option value="ventes">Ventes / hébergement</option><option value="mixte">Mixte</option>
          </select></label>
          <label>Rattachement<select className={styles.input} value={reglage.rattachement} onChange={e => setReglage({ ...reglage, rattachement: e.target.value })}>
            <option value="BNC">BNC</option><option value="BIC">BIC</option><option value="mixte">Mixte</option>
          </select></label>
          <label className={styles.coche}><input type="checkbox" checked={reglage.optionDemandee} onChange={e => setReglage({ ...reglage, optionDemandee: e.target.checked })} />J'ai demandé à payer la TVA (option)</label>
          <button className={styles.btnPrimary} type="submit">Enregistrer</button>
        </form>
      )}

      {panneau === 'simuler' && (
        <form onSubmit={simuler} className={styles.panneau}>
          <label>Si j'encaisse (HT)<input className={styles.input} type="number" step="0.01" min="0.01" required value={simu.montantHt} onChange={e => setSimu({ ...simu, montantHt: e.target.value })} /></label>
          <label>le<input className={styles.input} type="date" required value={simu.jour} onChange={e => setSimu({ ...simu, jour: e.target.value })} /></label>
          <button className={styles.btnPrimary} type="submit">Simuler</button>
          {resultat && <div className={styles.clientMeta}>
            Cumul {eur(resultat.cumul)} · {ETATS[resultat.etat][0]}
            {resultat.date_tva_due && ` · TVA due à partir du ${jourFr(resultat.date_tva_due)}`}<br />
            Facture sans TVA : {eur(resultat.franchise.ttc)} · avec TVA : {eur(resultat.tva.ttc)} (dont {eur(resultat.tva.tva)})
          </div>}
        </form>
      )}

      {panneau === 'bascule' && (
        <form onSubmit={basculer} className={styles.panneau}>
          {Object.entries(CASES).map(([cle, texte]) => (
            <label key={cle} className={styles.coche}><input type="checkbox" required checked={!!bascule.checklist[cle]} onChange={e => setBascule({ ...bascule, checklist: { ...bascule.checklist, [cle]: e.target.checked } })} />{texte}</label>
          ))}
          <label>Numéro de TVA<input className={styles.input} required placeholder={`FR.. ${r.siren}`} value={bascule.numeroTva} onChange={e => setBascule({ ...bascule, numeroTva: e.target.value })} /></label>
          <label>Date d'effet<input className={styles.input} type="date" required value={bascule.dateEffet} onChange={e => setBascule({ ...bascule, dateEffet: e.target.value })} /></label>
          <label className={styles.coche}><input type="checkbox" required checked={bascule.confirmation} onChange={e => setBascule({ ...bascule, confirmation: e.target.checked })} />Je confirme : mes factures porteront la TVA à partir de cette date. Forge ne prévient aucune administration.</label>
          <button className={styles.btnPrimary} type="submit">Passer à la TVA</button>
        </form>
      )}

      {panneau === 'recettes' && (
        <div>
          <form onSubmit={ajouterRecette} className={styles.panneau}>
            <label>Reçu le<input className={styles.input} type="date" required value={recette.jour} onChange={e => setRecette({ ...recette, jour: e.target.value })} /></label>
            <label>Montant HT<input className={styles.input} type="number" step="0.01" min="0.01" required value={recette.montantTtc} onChange={e => setRecette({ ...recette, montantTtc: e.target.value })} /></label>
            <label>Nature<select className={styles.input} value={recette.nature} onChange={e => setRecette({ ...recette, nature: e.target.value })}>
              <option value="">Comme la société</option><option value="services">Service</option><option value="ventes">Vente de biens</option>
            </select></label>
            <label>Libellé<input className={styles.input} value={recette.note} onChange={e => setRecette({ ...recette, note: e.target.value })} /></label>
            <button className={styles.btnSecondary} type="submit">Ajouter hors facture</button>
          </form>
          {recettes.map(e => (
            <div key={e.id} className={styles.jaugeTexte}>
              <span>{jourFr(e.jour)} · {eur(e.montantTtc)} · {e.factureId ? 'sur facture' : e.note || 'hors facture'}</span>
              {!e.factureId && <button className={styles.btnDanger} onClick={() => oterRecette(e.id)}>✕</button>}
            </div>
          ))}
        </div>
      )}

      {panneau === 'journal' && (
        <table className={styles.table}>
          <thead><tr><th>Date</th><th>Évènement</th><th>Avant</th><th>Après</th><th>Cumul</th></tr></thead>
          <tbody>{journal.map((j, i) => (
            <tr key={i}><td>{jourFr(j.jour.slice(0, 10))}</td><td>{j.evenement}</td><td>{j.ancien}</td><td>{j.nouveau}</td><td>{eur(j.cumul)}</td></tr>
          ))}</tbody>
        </table>
      )}
    </section>
  )
}
