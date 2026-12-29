import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  api,
  STATUS_EM_ANDAMENTO,
  STATUS_NAO_LIDOS,
  type AnaliseCompleta,
  type Anexo,
  type CampoEvidencia,
  type ContratoDetalhe as Detalhe,
  type EventoJob,
  type LeituraAnexo,
  type PaginaTexto,
} from '../api'
import Badge from '../components/Badge'
import { BadgeConfianca, BadgeRevisao, rotuloIndice } from '../components/BadgesIA'
import EvidenciaCampo from '../components/EvidenciaCampo'
import Titulo from '../components/Titulo'
import { dataHora, dataSimples, dinheiro, plural, tamanho } from '../formatos'

function Campo({ rotulo, valor }: { rotulo: string; valor: string | number | null | undefined }) {
  return (
    <div>
      <div className="text-xs text-texto-secundario">{rotulo}</div>
      <div className="break-words text-sm font-medium">{valor ?? '—'}</div>
    </div>
  )
}

function regexDoTrecho(trecho: string): RegExp | null {
  const t = trecho.trim()
  if (t.length < 8) return null
  const padrao = t
    .split(/\s+/)
    .map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    .join('\\s+')
  return new RegExp(padrao, 'gi')
}

function Destacado({ texto, trechos }: { texto: string; trechos: string[] }) {
  const faixas: [number, number][] = []
  for (const t of trechos) {
    const re = regexDoTrecho(t)
    if (!re) continue
    for (const m of texto.matchAll(re)) faixas.push([m.index!, m.index! + m[0].length])
  }
  if (faixas.length === 0) return <>{texto}</>
  faixas.sort((a, b) => a[0] - b[0])
  const partes: ReactNode[] = []
  let pos = 0
  faixas.forEach(([ini, fim], i) => {
    if (ini < pos) return
    partes.push(texto.slice(pos, ini))
    partes.push(
      <mark key={i} className="rounded bg-primary-100 px-0.5 text-primary-900 ring-1 ring-primary-300">
        {texto.slice(ini, fim)}
      </mark>,
    )
    pos = fim
  })
  partes.push(texto.slice(pos))
  return <>{partes}</>
}

const ROTULO_CATEGORIA: Record<string, string> = {
  principal: 'Documento principal',
  contrato: 'Documento do contrato',
  suporte: 'Suporte',
  revisao: 'Revisão',
  compartilhado: 'Compartilhado',
  outro: 'Outro',
}

const INFO_TEXTO: Record<string, { rotulo: string; explicacao?: string }> = {
  vazio_precisa_ocr: {
    rotulo: 'Escaneado – precisa OCR',
    explicacao: 'Este PDF parece ser uma imagem escaneada: quase não tem texto. Será preciso OCR para analisá-lo.',
  },
  ilegivel_precisa_ocr: {
    rotulo: 'Texto ilegível – precisa OCR',
    explicacao:
      'O PDF tem caracteres, mas eles não formam texto legível (fonte sem mapeamento). O conteúdo não foi lido; será preciso OCR.',
  },
  imagem_precisa_ocr: {
    rotulo: 'Imagem – precisa OCR',
    explicacao: 'Este anexo é uma imagem, não um PDF. O conteúdo não foi lido; será preciso OCR.',
  },
  nao_suportado: {
    rotulo: 'Tipo não suportado',
    explicacao: 'Este tipo de arquivo ainda não é lido pela aplicação. Confira o anexo manualmente.',
  },
}

function BadgeDownload({ a }: { a: Anexo }) {
  switch (a.download_status) {
    case 'baixado':
      return <Badge cor="sucesso">Baixado</Badge>
    case 'erro':
      return <Badge cor="erro">Erro no download</Badge>
    case 'ignorado':
      return <Badge cor="neutro">Ignorado ({a.datatype_code})</Badge>
    default:
      return <Badge cor="neutro">Pendente</Badge>
  }
}

function BadgeTexto({ a }: { a: Anexo }) {
  if (a.texto_status === 'ok') return <Badge cor="roxo">Texto extraído</Badge>
  if (a.texto_status === 'erro') return <Badge cor="erro">Erro na extração</Badge>
  const info = a.texto_status ? INFO_TEXTO[a.texto_status] : undefined
  return info ? <Badge cor="alerta">{info.rotulo}</Badge> : null
}

function SeloLeitura({ leitura }: { leitura: LeituraAnexo }) {
  if (leitura.paginas === 0) return null
  const media = leitura.confianca_media_ocr != null ? ` · média ${Math.round(leitura.confianca_media_ocr)}%` : ''
  return (
    <>
      {leitura.paginas_ocr === 0 ? (
        <Badge cor="neutro">Texto nativo</Badge>
      ) : (
        <Badge cor="alerta">{`Lido por OCR · ${plural(leitura.paginas_ocr, 'página')}${media}`}</Badge>
      )}
      {leitura.paginas_baixa_confianca > 0 && (
        <Badge cor="erro">
          {plural(leitura.paginas_baixa_confianca, 'página com baixa confiança', 'páginas com baixa confiança')}
        </Badge>
      )}
    </>
  )
}

function rotuloOrigemPagina(p: PaginaTexto): string {
  if (p.origem === 'ocr') return p.confianca_ocr != null ? `OCR · ${Math.round(p.confianca_ocr)}%` : 'OCR'
  const rotulos: Record<string, string> = {
    nativo: 'Texto nativo',
    formulario: 'Texto nativo (formulário)',
    email: 'E-mail',
    office: 'Documento Office',
    texto: 'Texto',
  }
  return rotulos[p.origem] ?? p.origem
}

function TextoPorPagina({ docId, trechos }: { docId: number; trechos: string[] }) {
  const [paginas, setPaginas] = useState<PaginaTexto[] | null>(null)
  const [erro, setErro] = useState<string | null>(null)

  useEffect(() => {
    let vivo = true
    api
      .paginasAnexo(docId)
      .then((p) => vivo && setPaginas(p))
      .catch((e) => vivo && setErro((e as Error).message))
    return () => {
      vivo = false
    }
  }, [docId])

  if (erro) return <p className="text-sm text-erro">{erro}</p>
  if (!paginas) return <p className="text-sm text-texto-secundario">Carregando páginas...</p>
  if (paginas.length === 0) return <p className="text-sm text-texto-secundario">Este anexo não tem páginas lidas.</p>
  return (
    <ol className="flex flex-col gap-3">
      {paginas.map((p) => (
        <li key={p.numero} className="rounded-xl border border-borda p-3">
          <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-texto-secundario">
            <span className="font-medium text-texto">Página {p.numero}</span>
            <Badge cor={p.origem === 'ocr' ? 'alerta' : 'neutro'}>{rotuloOrigemPagina(p)}</Badge>
            {p.alertas.includes('baixa_confianca') && <Badge cor="erro">Baixa confiança</Badge>}
            <span>{plural(p.caracteres, 'caractere')}</span>
          </div>
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs leading-relaxed">
            <Destacado texto={p.texto} trechos={trechos} />
          </pre>
        </li>
      ))}
    </ol>
  )
}

function CartaoAnexo({ a, trechos }: { a: Anexo; trechos: string[] }) {
  const [aberto, setAberto] = useState(false)
  const [abertoPaginas, setAbertoPaginas] = useState(false)
  const mostraTexto = a.texto_status === 'ok' && !!a.texto_extraido
  const temPaginas = !!a.leitura && a.leitura.paginas > 0
  return (
    <div className="rounded-xl border border-borda p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="break-all font-medium">{a.file_name ?? `(sem nome – ${a.datatype_code})`}</div>
          <div className="mt-1 text-xs text-texto-secundario">
            {[a.categoria ? ROTULO_CATEGORIA[a.categoria] ?? a.categoria : null, dataHora(a.oracle_creation_date), tamanho(a.file_length)]
              .filter(Boolean)
              .join(' · ')}
            {a.paginas != null && ` · ${plural(a.paginas, 'página')}`}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <BadgeDownload a={a} />
          <BadgeTexto a={a} />
          {a.leitura && <SeloLeitura leitura={a.leitura} />}
        </div>
      </div>
      {a.download_error && <p className="mt-2 text-xs text-erro">{a.download_error}</p>}
      {a.texto_status && INFO_TEXTO[a.texto_status]?.explicacao && (
        <p className="mt-2 rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-800">{INFO_TEXTO[a.texto_status].explicacao}</p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {a.tem_arquivo && (
          <a className="btn-secundario px-3 py-1.5 text-xs" href={api.urlArquivo(a.attached_document_id)} target="_blank" rel="noreferrer">
            {a.content_type?.includes('pdf') ? 'Abrir PDF' : 'Baixar arquivo'}
          </a>
        )}
        {mostraTexto && (
          <button className="btn-secundario px-3 py-1.5 text-xs" onClick={() => setAberto(!aberto)}>
            {aberto ? 'Esconder texto' : 'Ver texto extraído'}
          </button>
        )}
        {temPaginas && (
          <button className="btn-secundario px-3 py-1.5 text-xs" onClick={() => setAbertoPaginas(!abertoPaginas)}>
            {abertoPaginas ? 'Esconder páginas' : 'Ver texto por página'}
          </button>
        )}
      </div>
      {aberto && (
        <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-borda bg-fundo2 p-4 font-mono text-xs leading-relaxed">
          <Destacado texto={a.texto_extraido ?? ''} trechos={trechos} />
        </pre>
      )}
      {abertoPaginas && (
        <div className="mt-3 rounded-xl border border-borda bg-fundo2 p-3">
          <TextoPorPagina docId={a.attached_document_id} trechos={trechos} />
        </div>
      )}
    </div>
  )
}

function Resposta({ pergunta, resposta, trecho }: { pergunta: string; resposta: ReactNode; trecho?: string | null }) {
  return (
    <div className="border-b border-borda py-4 first:pt-0 last:border-0 last:pb-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm text-texto-secundario">{pergunta}</span>
        <span className="text-sm font-medium">{resposta}</span>
      </div>
      {trecho && (
        <blockquote className="mt-2 rounded-r-xl border-l-4 border-primary-500 bg-primary-50 px-3 py-2 text-sm italic text-primary-900">
          “{trecho}”
        </blockquote>
      )}
    </div>
  )
}

function BlocoAnalise({
  a,
  fimErp,
  campos,
  anexos,
}: {
  a: AnaliseCompleta
  fimErp: string | null
  campos: CampoEvidencia[]
  anexos: Anexo[]
}) {
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <BadgeConfianca confianca={a.confianca} />
        <BadgeRevisao a={a} />
        {a.modelo_usado?.startsWith('mock') && <Badge cor="alerta">IA SIMULADA – não é IA real</Badge>}
      </div>
      {a.resumo && <p className="mb-4 rounded-xl bg-fundo2 px-4 py-3 text-sm">{a.resumo}</p>}
      {campos.length > 0 ? (
        <div className="grid gap-3 md:grid-cols-2">
          {campos.map((c) => (
            <EvidenciaCampo
              key={c.campo}
              campo={c}
              anexo={anexos.find((x) => x.attached_document_id === c.attached_document_id)}
              calculadaPorPrazo={!!a.vigencia_calculada}
              fimErp={fimErp}
            />
          ))}
        </div>
      ) : (
        <>
          {a.analisado_em && (
            <p className="mb-4 rounded-xl bg-amber-50 px-4 py-3 text-sm text-amber-800">
              Análise anterior à verificação de evidências: reanalise para ver o status por campo.
            </p>
          )}
          <Resposta
            pergunta="Índice de reajuste"
            resposta={
              <>
                {rotuloIndice(a.indice_reajuste)}
                {a.periodicidade_reajuste && <span className="text-texto-secundario"> · {a.periodicidade_reajuste}</span>}
              </>
            }
            trecho={a.trecho_reajuste}
          />
          <Resposta
            pergunta="Cláusula de confidencialidade"
            resposta={a.tem_clausula_confidencialidade === 'sim' ? 'Sim' : 'Não encontrada'}
            trecho={a.trecho_confidencialidade}
          />
          <Resposta pergunta="Menciona LGPD" resposta={a.menciona_lgpd ? 'Sim' : 'Não encontrada'} trecho={a.trecho_lgpd} />
          <Resposta
            pergunta="Fim de vigência no PDF"
            resposta={
              <>
                {a.data_fim_vigencia_pdf ? dataSimples(a.data_fim_vigencia_pdf) : 'Não encontrada'}
                <span className="text-texto-secundario"> (ERP: {dataSimples(fimErp)})</span>
              </>
            }
          />
        </>
      )}
      {a.avisos.length > 0 && (
        <details className="mt-4 text-xs text-texto-secundario">
          <summary className="cursor-pointer">Avisos da análise ({a.avisos.length})</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            {a.avisos.map((x, i) => (
              <li key={i}>{x}</li>
            ))}
          </ul>
        </details>
      )}
      <p className="mt-4 text-xs text-texto-secundario">
        Analisado em {dataHora(a.analisado_em)} · {a.modelo_usado ?? '—'}
      </p>
    </>
  )
}

function Revisao({ id, a, aoSalvar }: { id: number; a: AnaliseCompleta; aoSalvar: () => void }) {
  const [obs, setObs] = useState(a.observacao_revisao ?? '')
  const [salvando, setSalvando] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; texto: string } | null>(null)

  async function salvar(revisado: boolean) {
    if (!revisado && !window.confirm('Desfazer a marca de "Revisado" deste contrato?')) return
    setSalvando(true)
    setMsg(null)
    try {
      await api.marcarRevisao(id, revisado, obs.trim() || null)
      aoSalvar()
      setMsg({ ok: true, texto: revisado ? 'Marcado como revisado.' : 'Revisão desfeita.' })
    } catch (e) {
      setMsg({ ok: false, texto: (e as Error).message })
    } finally {
      setSalvando(false)
    }
  }

  return (
    <div className="mt-6 border-t border-borda pt-4">
      <label htmlFor="obs" className="rotulo">
        Observação da revisão
      </label>
      <textarea
        id="obs"
        className="campo min-h-[80px]"
        maxLength={2000}
        placeholder="Ex.: conferido no PDF original; índice correto."
        value={obs}
        onChange={(e) => setObs(e.target.value)}
      />
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button className="btn-primario" disabled={salvando} onClick={() => salvar(true)}>
          {a.revisado_por_humano ? 'Salvar observação' : 'Marcar como revisado'}
        </button>
        {a.revisado_por_humano && (
          <button className="btn-secundario" disabled={salvando} onClick={() => salvar(false)}>
            Desfazer revisão
          </button>
        )}
        {a.revisado_em && <span className="text-xs text-texto-secundario">Revisado em {dataHora(a.revisado_em)}</span>}
        {msg && <span className={`text-sm ${msg.ok ? 'text-emerald-700' : 'text-erro'}`}>{msg.texto}</span>}
      </div>
    </div>
  )
}

export default function ContratoDetalhe() {
  const { id } = useParams()
  const [c, setC] = useState<Detalhe | null>(null)
  const [erro, setErro] = useState<string | null>(null)
  const [reanalise, setReanalise] = useState<EventoJob | null>(null)
  const [erroReanalise, setErroReanalise] = useState<string | null>(null)
  const [enviandoReanalise, setEnviandoReanalise] = useState(false)
  const fonteRef = useRef<EventSource | null>(null)

  const carregar = useCallback(() => {
    if (id) api.contrato(id).then(setC).catch((e) => setErro(e.message))
  }, [id])

  useEffect(() => {
    carregar()
    return () => fonteRef.current?.close()
  }, [carregar])

  async function reanalisar() {
    if (!c || enviandoReanalise) return
    if (
      c.analise?.revisado_por_humano &&
      !window.confirm('Este contrato já foi revisado. Reanalisar desfaz a marca de "Revisado" (a observação é mantida). Continuar?')
    )
      return
    setErroReanalise(null)
    setEnviandoReanalise(true)
    try {
      const { id: jobId } = await api.iniciarAnalise({ somente_nao_analisados: false, ids: [c.agreement_header_id], limite: null })
      setReanalise({ id: jobId, status: 'rodando', etapa_atual: 'Iniciando', total: 0, processados: 0, sucesso: 0, erros: 0, ultimas_linhas_log: [] })
      fonteRef.current?.close()
      const fonte = new EventSource(api.urlStream(jobId))
      fonteRef.current = fonte
      fonte.onmessage = (ev) => setReanalise(JSON.parse(ev.data) as EventoJob)
      fonte.onerror = () => {
        fonte.close()
        setReanalise(null)
        setErroReanalise('Conexão com o servidor perdida durante a análise. Recarregue a página para ver o resultado.')
      }
      fonte.addEventListener('fim', () => {
        fonte.close()
        carregar()
      })
    } catch (e) {
      setErroReanalise((e as Error).message)
    } finally {
      setEnviandoReanalise(false)
    }
  }

  if (erro)
    return (
      <div className="cartao text-sm text-erro">
        {erro}{' '}
        <Link to="/contratos" className="ml-2 text-primary-600 underline">
          Voltar
        </Link>
      </div>
    )
  if (!c) return <p className="text-sm text-texto-secundario">Carregando...</p>

  const a = c.analise
  const trechos = [a?.trecho_reajuste, a?.trecho_confidencialidade, a?.trecho_lgpd].filter((x): x is string => !!x)
  const reanalisando = !!reanalise && STATUS_EM_ANDAMENTO.includes(reanalise.status)
  const temArquivo = c.anexos.some((x) => x.download_status === 'baixado')
  const naoLidos = c.anexos.filter((x) => x.texto_status && STATUS_NAO_LIDOS.includes(x.texto_status)).length

  return (
    <div className="max-w-5xl">
      <Link to="/contratos" className="mb-4 inline-block text-sm text-primary-600 hover:underline">
        ← Contratos
      </Link>
      <Titulo
        titulo={`Contrato ${c.agreement_number ?? c.agreement_header_id}`}
        subtitulo={c.supplier ?? undefined}
        acoes={
          temArquivo ? (
            <button className="btn-primario" onClick={reanalisar} disabled={reanalisando || enviandoReanalise}>
              {reanalisando ? 'Analisando...' : a?.analisado ? 'Reanalisar' : 'Analisar agora'}
            </button>
          ) : undefined
        }
      />

      {(reanalise || erroReanalise) && (
        <div
          className={`mb-6 rounded-xl border px-4 py-3 text-sm ${
            erroReanalise || reanalise?.status === 'erro' || (reanalise && reanalise.erros > 0)
              ? 'border-red-200 bg-red-50 text-red-700'
              : 'border-primary-100 bg-primary-50 text-primary-900'
          }`}
          role="status"
        >
          {erroReanalise ??
            (reanalisando
              ? `Analisando com IA... ${reanalise?.etapa_atual ?? ''}`
              : reanalise?.erros
                ? `A análise falhou: ${reanalise.ultimas_linhas_log.find((l) => l.includes('erro')) ?? 'veja o histórico em Análise com IA.'}`
                : 'Análise concluída.')}
        </div>
      )}

      {c.alertas.length > 0 && (
        <div className="mb-6 flex flex-col gap-2">
          {c.alertas.map((al, i) => (
            <div
              key={i}
              className={`rounded-xl border px-4 py-3 text-sm ${
                al.nivel === 'erro'
                  ? 'border-red-200 bg-red-50 text-red-700'
                  : al.nivel === 'info'
                    ? 'border-primary-100 bg-primary-50 text-primary-900'
                    : 'border-amber-200 bg-amber-50 text-amber-800'
              }`}
            >
              <strong className="mr-1">{al.nivel === 'erro' ? 'Erro:' : al.nivel === 'info' ? 'Atenção:' : 'Alerta:'}</strong>
              {al.mensagem}
              {al.motivos && al.motivos.length > 0 && (
                <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs">
                  {al.motivos.map((m, j) => (
                    <li key={j}>{m}</li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </div>
      )}

      <section className="cartao mb-6">
        <h2 className="mb-4 text-lg font-semibold">Análise da IA</h2>
        {a?.analisado ? (
          <>
            <BlocoAnalise a={a} fimErp={c.end_date} campos={c.campos} anexos={c.anexos} />
            <Revisao id={c.agreement_header_id} a={a} aoSalvar={carregar} />
          </>
        ) : a?.motivo_sem_analise ? (
          <>
            <div className="mb-2 flex flex-wrap gap-2">
              <BadgeRevisao a={a} />
            </div>
            <p className="rounded-xl bg-amber-50 px-4 py-3 text-sm text-amber-800">
              <strong>{a.motivo_sem_analise}.</strong> As perguntas (reajuste, confidencialidade, LGPD, vigência) não foram
              respondidas: confira os anexos manualmente.
            </p>
            <Revisao id={c.agreement_header_id} a={a} aoSalvar={carregar} />
          </>
        ) : (
          <p className="text-sm text-texto-secundario">
            {temArquivo
              ? 'Este contrato ainda não foi analisado. Use "Analisar agora" ou a tela Análise com IA.'
              : 'Sem anexos baixados: não há o que analisar.'}
          </p>
        )}
      </section>

      <section className="cartao mb-6">
        <h2 className="mb-4 text-lg font-semibold">Dados do ERP</h2>
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          <Campo rotulo="ID Oracle" valor={c.agreement_header_id} />
          <Campo rotulo="Status" valor={c.status} />
          <Campo rotulo="BU" valor={c.procurement_bu} />
          <Campo rotulo="CNPJ / Site" valor={c.supplier_cnpj} />
          <Campo rotulo="Início" valor={dataSimples(c.start_date)} />
          <Campo rotulo="Fim vigência" valor={dataSimples(c.end_date)} />
          <Campo rotulo="Valor" valor={dinheiro(c.amount, c.currency)} />
          <Campo rotulo="Liberado" valor={dinheiro(c.released_amount, c.currency)} />
          <Campo rotulo="Revisão" valor={c.revision_number} />
          <Campo rotulo="Comprador" valor={c.buyer} />
          <Campo rotulo="Atualizado no Oracle" valor={dataHora(c.oracle_last_update)} />
          <Campo rotulo="Sincronizado em" valor={dataHora(c.synced_at)} />
        </div>
        {c.description && <p className="mt-4 text-sm text-texto-secundario">{c.description}</p>}
      </section>

      <section className="cartao">
        <h2 className="mb-1 text-lg font-semibold">Anexos ({c.anexos.length})</h2>
        <p className="mb-4 text-xs text-texto-secundario">
          {naoLidos > 0 ? `${plural(naoLidos, 'anexo não pôde', 'anexos não puderam')} ser lido${naoLidos === 1 ? '' : 's'}. ` : ''}
          {trechos.length > 0 && 'No texto extraído, os trechos citados pela IA aparecem destacados.'}
        </p>
        {c.anexos.length === 0 ? (
          <p className="text-sm text-texto-secundario">
            {c.has_attachments ? 'Anexos ainda não carregados.' : 'Este contrato não tem anexos no Oracle.'}
          </p>
        ) : (
          <div className="flex flex-col gap-3">
            {c.anexos.map((x) => (
              <CartaoAnexo key={x.attached_document_id} a={x} trechos={trechos} />
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
