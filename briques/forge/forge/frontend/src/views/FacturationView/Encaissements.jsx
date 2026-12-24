import { useState, useEffect, useCallback } from 'react'
import { req, post, eur, aujourdhui, jourFr } from './api'
import styles from './Facturation.module.css'

export default function Encaissements({ doc, onChange }) {
  const [items, setItems] = useState([])
  const [reste, setReste] = useState(null)
  const [montant, setMontant] = useState('')
  const [jour, setJour] = useState(aujourdhui())
  const [erreur, setErreur] = useState('')

  const charger = useCallback(async () => {
    setErreur('')
    try {
      const r = await req(`/api/tva/encaissements?factureId=${doc.id}`)
      setItems(r.items)
      setReste(r.resteDu)
      setMontant(r.resteDu > 0 ? r.resteDu : '')
    } catch (e) { setErreur(e.message) }
  }, [doc.id, doc.statut])

  useEffect(() => { charger() }, [charger])

  async function agir(action) {
    try { await action(); await charger(); onChange() } catch (e) { setErreur(e.message) }
  }
  const ajouter = e => {
    e.preventDefault()
    agir(() => post('/api/tva/encaissements', { factureId: doc.id, jour, montantTtc: +montant }))
  }
  const supprimer = id => {
    if (confirm('Supprimer cet encaissement ?')) agir(() => req(`/api/tva/encaissements/${id}`, { method: 'DELETE' }))
  }

  return (
    <div className={styles.clientBlock}>
      <div className={styles.lignesHeader}><span>Encaissements</span><span>Reste dû {reste === null ? '' : eur(reste)}</span></div>
      {items.map(i => (
        <div key={i.id} className={styles.jaugeTexte}>
          <span>{jourFr(i.jour)} · {eur(i.montantTtc)}</span>
          <button className={styles.btnDanger} onClick={() => supprimer(i.id)}>✕</button>
        </div>
      ))}
      {reste > 0 && (
        <form onSubmit={ajouter} className={styles.ligne}>
          <input className={styles.input} style={{ width: 140 }} type="number" step="0.01" min="0.01" max={reste} required value={montant} onChange={e => setMontant(e.target.value)} />
          <input className={styles.input} style={{ width: 160 }} type="date" required value={jour} onChange={e => setJour(e.target.value)} />
          <button className={styles.btnSecondary} type="submit">Encaisser</button>
        </form>
      )}
      {erreur && <div className={styles.erreur}>{erreur}</div>}
    </div>
  )
}
