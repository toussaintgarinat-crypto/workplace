import { token } from '../../services/api'

export async function req(path, opts = {}) {
  const t = token.get()
  const res = await fetch(path, {
    ...opts,
    headers: { 'Content-Type': 'application/json', ...(t ? { Authorization: `Bearer ${t}` } : {}), ...opts.headers },
  })
  if (!res.ok) {
    const corps = await res.json().catch(() => ({}))
    throw new Error(typeof corps.detail === 'string' ? corps.detail : corps.error || 'Erreur')
  }
  return res.json()
}

export const post = (path, body) => req(path, { method: 'POST', body: JSON.stringify(body) })
export const eur = n => `${(n ?? 0).toLocaleString('fr-FR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} €`
export const aujourdhui = () => new Date().toLocaleDateString('fr-CA') // AAAA-MM-JJ, heure locale
export const jourFr = iso => (iso ? iso.split('-').reverse().join('/') : '')
