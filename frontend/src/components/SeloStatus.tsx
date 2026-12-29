import type { StatusCampo } from '../api'
import Badge from './Badge'

const ROTULO: Record<StatusCampo, string> = {
  confirmado: 'Confirmado',
  ausente: 'Ausente',
  indeterminado: 'Indeterminado',
  conflito: 'Conflito',
}

const DICA: Record<StatusCampo, string> = {
  confirmado: 'Confirmado: a evidência foi conferida no texto do documento.',
  ausente: 'Ausente: não está no contrato, e todo o contrato foi lido.',
  indeterminado: 'Indeterminado: faltou ler documento, então não dá para afirmar que não existe.',
  conflito: 'Conflito: os documentos ou a evidência não batem. Precisa de revisão humana.',
}

const SIMBOLO: Record<StatusCampo, string> = { confirmado: '✓', ausente: '–', indeterminado: '?', conflito: '!' }

const COR: Record<StatusCampo, 'sucesso' | 'neutro' | 'alerta' | 'erro'> = {
  confirmado: 'sucesso',
  ausente: 'neutro',
  indeterminado: 'alerta',
  conflito: 'erro',
}

const ABREVIACAO: Record<string, string> = {
  Índice: 'Índ.',
  Confidencialidade: 'Conf.',
  LGPD: 'LGPD',
  Vigência: 'Vig.',
}

export default function SeloStatus({
  status,
  campo,
  compacto = false,
}: {
  status: StatusCampo | null
  campo?: string
  compacto?: boolean
}) {
  if (!status) {
    return <Badge cor="neutro">Sem status</Badge>
  }
  const prefixo = campo ? `${campo} · ` : ''
  const texto = compacto && campo ? `${ABREVIACAO[campo] ?? campo} ${SIMBOLO[status]}` : `${SIMBOLO[status]} ${ROTULO[status]}`
  return (
    <span title={`${prefixo}${DICA[status]}`} className="inline-flex">
      <Badge cor={COR[status]}>{texto}</Badge>
    </span>
  )
}
