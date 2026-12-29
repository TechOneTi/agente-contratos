import type { AnaliseResumo } from '../api'
import Badge from './Badge'

export function rotuloIndice(indice: string | null | undefined): string {
  if (!indice) return '—'
  if (indice === 'nao_encontrado') return 'Não encontrado'
  if (indice === 'outro') return 'Outro'
  return indice
}

const naoAnalisado = <span className="text-xs text-texto-secundario">—</span>

export function BadgeIndice({ a }: { a: AnaliseResumo | null }) {
  if (!a?.analisado) return naoAnalisado
  if (a.indice_reajuste === 'nao_encontrado') return <Badge cor="neutro">Não encontrado</Badge>
  return <Badge cor="roxo">{rotuloIndice(a.indice_reajuste)}</Badge>
}

export function BadgeConfidencialidade({ a }: { a: AnaliseResumo | null }) {
  if (!a?.analisado) return naoAnalisado
  return a.tem_clausula_confidencialidade === 'sim' ? (
    <Badge cor="sucesso">Sim</Badge>
  ) : (
    <Badge cor="alerta">Não encontrada</Badge>
  )
}

export function BadgeLgpd({ a }: { a: AnaliseResumo | null }) {
  if (!a?.analisado) return naoAnalisado
  return a.menciona_lgpd ? <Badge cor="sucesso">Menciona</Badge> : <Badge cor="neutro">Não encontrada</Badge>
}

export function BadgeRevisao({ a }: { a: AnaliseResumo | null }) {
  if (a?.revisado_por_humano) return <Badge cor="sucesso">Revisado</Badge>
  if (a?.motivo_sem_analise && !a.analisado) return <Badge cor="alerta">Precisa revisão (sem IA)</Badge>
  if (a?.ultimo_erro && !a.analisado) return <Badge cor="erro">Erro na análise</Badge>
  if (!a?.analisado) return <Badge cor="neutro">Não analisado</Badge>
  if (a.precisa_revisao) return <Badge cor="alerta">Precisa revisão</Badge>
  return <Badge cor="roxo">OK</Badge>
}

export function BadgeConfianca({ confianca }: { confianca: string | null }) {
  if (!confianca) return null
  const mapa: Record<string, ['sucesso' | 'alerta' | 'erro', string]> = {
    alta: ['sucesso', 'Confiança alta'],
    media: ['alerta', 'Confiança média'],
    baixa: ['erro', 'Confiança baixa'],
  }
  const [cor, texto] = mapa[confianca] ?? ['alerta', confianca]
  return <Badge cor={cor}>{texto}</Badge>
}

export function BadgeModoIA({ modo }: { modo: string | undefined }) {
  if (!modo) return null
  if (modo === 'mock') return <Badge cor="alerta">IA SIMULADA (mock) – não é IA real</Badge>
  if (modo === 'cli') return <Badge cor="roxo">Modo cli · Claude Code</Badge>
  return <Badge cor="roxo">Modo api · Anthropic</Badge>
}
