export function dataHora(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' })
}

export function dataSimples(valor: string | null | undefined): string {
  if (!valor) return '—'
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(valor)
  return m ? `${m[3]}/${m[2]}/${m[1]}` : valor
}

export function dinheiro(valor: string | null, moeda: string | null): string {
  if (valor === null || valor === undefined) return '—'
  const n = Number(valor)
  if (Number.isNaN(n)) return valor
  try {
    return n.toLocaleString('pt-BR', { style: 'currency', currency: moeda || 'BRL' })
  } catch {
    return `${moeda ?? ''} ${n.toLocaleString('pt-BR', { minimumFractionDigits: 2 })}`
  }
}

export function tamanho(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return '—'
  const num = (n: number) => n.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${num(bytes / 1024)} KB`
  return `${num(bytes / 1024 / 1024)} MB`
}

export function plural(n: number, singular: string, plural?: string): string {
  return `${n.toLocaleString('pt-BR')} ${n === 1 ? singular : (plural ?? `${singular}s`)}`
}

export function duracao(inicio: string | null, fim: string | null): string {
  if (!inicio) return '—'
  const ms = (fim ? new Date(fim) : new Date()).getTime() - new Date(inicio).getTime()
  const s = Math.max(0, Math.round(ms / 1000))
  if (s < 60) return `${s}s`
  const min = Math.floor(s / 60)
  if (min < 60) return `${min}min ${s % 60}s`
  return `${Math.floor(min / 60)}h ${min % 60}min`
}
