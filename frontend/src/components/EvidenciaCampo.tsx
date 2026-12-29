import { api, type Anexo, type CampoEvidencia, type CampoTela } from '../api'
import { dataSimples } from '../formatos'
import Badge from './Badge'
import { rotuloIndice } from './BadgesIA'
import SeloStatus from './SeloStatus'

const TITULO: Record<CampoTela, { titulo: string; campo: string }> = {
  indice: { titulo: 'Índice de reajuste', campo: 'Índice' },
  confidencialidade: { titulo: 'Cláusula de confidencialidade', campo: 'Confidencialidade' },
  lgpd: { titulo: 'Menciona LGPD', campo: 'LGPD' },
  vigencia: { titulo: 'Fim de vigência', campo: 'Vigência' },
}

function valorDoCampo(c: CampoEvidencia): string {
  if (c.status === 'conflito') return 'Em conflito'
  if (c.status === 'indeterminado') return 'Não dá para afirmar'
  if (c.status === 'ausente') return c.campo === 'indice' ? 'Não encontrado' : 'Não encontrada'
  if (c.status !== 'confirmado') return '—'
  if (c.campo === 'indice') return c.valor === 'sem_reajuste' ? 'Sem reajuste' : rotuloIndice(c.valor)
  if (c.campo === 'vigencia') return c.valor ? dataSimples(c.valor) : '—'
  if (c.campo === 'lgpd') return c.valor === 'sim' ? 'Menciona' : 'Não encontrada'
  return c.valor === 'sim' ? 'Sim' : 'Não encontrada'
}

export default function EvidenciaCampo({
  campo,
  anexo,
  calculadaPorPrazo,
  fimErp,
}: {
  campo: CampoEvidencia
  anexo: Anexo | undefined
  calculadaPorPrazo: boolean
  fimErp: string | null
}) {
  const t = TITULO[campo.campo]
  const linkPagina =
    anexo && anexo.tem_arquivo && anexo.content_type?.includes('pdf') && campo.pagina != null
      ? api.urlArquivoNaPagina(anexo.attached_document_id, campo.pagina)
      : null
  const temEvidencia = !!campo.documento || !!campo.trecho
  const confirmado = campo.status === 'confirmado'

  return (
    <div className="rounded-xl border border-borda p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="text-sm font-medium text-texto-secundario">{t.titulo}</h3>
        <SeloStatus status={campo.status} campo={t.campo} />
      </div>

      <p className="mt-2 text-base font-semibold">
        {valorDoCampo(campo)}
        {campo.campo === 'vigencia' && confirmado && (
          <span className="block text-xs font-normal text-texto-secundario">
            {calculadaPorPrazo ? 'Calculada a partir do prazo do contrato' : 'Data escrita no documento'}
            {fimErp && ` · ERP: ${dataSimples(fimErp)}`}
          </span>
        )}
      </p>

      {campo.motivos.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-texto-secundario">
          {campo.motivos.map((m, i) => (
            <li key={i}>{m}</li>
          ))}
        </ul>
      )}

      {temEvidencia && (
        <div className="mt-3 border-t border-borda pt-3">
          <div className="flex flex-wrap items-center gap-2 text-xs text-texto-secundario">
            <span className="break-all">
              Evidência: {campo.file_name ?? 'documento'}
              {campo.documento && ` (${campo.documento})`}
              {campo.pagina != null && ` · página ${campo.pagina}`}
            </span>
            {campo.origem_pagina === 'ocr' && (
              <Badge cor="alerta">
                Lido por OCR{campo.confianca_pagina != null && ` · ${Math.round(campo.confianca_pagina)}%`}
              </Badge>
            )}
            {confirmado && campo.segunda_passada && <Badge cor="roxo">Confirmado na 2ª passada</Badge>}
          </div>
          {campo.trecho && (
            <blockquote className="mt-2 rounded-r-xl border-l-4 border-primary-500 bg-primary-50 px-3 py-2 text-sm italic text-primary-900">
              “{campo.trecho}”
            </blockquote>
          )}
          {linkPagina && (
            <a className="btn-secundario mt-3 px-3 py-1.5 text-xs" href={linkPagina} target="_blank" rel="noreferrer">
              Abrir na página
            </a>
          )}
        </div>
      )}
    </div>
  )
}
