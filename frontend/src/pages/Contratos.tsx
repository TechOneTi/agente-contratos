import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, baixarArquivo, type AnaliseResumo, type ContratoResumo } from '../api'
import Badge from '../components/Badge'
import { BadgeConfidencialidade, BadgeIndice, BadgeLgpd, BadgeRevisao } from '../components/BadgesIA'
import SeloStatus from '../components/SeloStatus'
import Titulo from '../components/Titulo'
import { dataSimples, dinheiro, plural } from '../formatos'

const MESES = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']

const STATUS_CAMPO: [string, string][] = [
  ['confirmado', 'Confirmado'],
  ['ausente', 'Ausente'],
  ['indeterminado', 'Indeterminado'],
  ['conflito', 'Conflito'],
]
const ROTULO_STATUS = Object.fromEntries(STATUS_CAMPO)

const FILTROS_EXTRAS: Record<string, (v: string) => string> = {
  vence_mes: (v) => {
    const [a, m] = v.split('-')
    return `Vence em ${MESES[Number(m) - 1] ?? m}/${a}`
  },
  analisado: (v) => (v === 'true' ? 'Somente analisados' : 'Somente não analisados'),
  com_anexo: (v) => (v === 'true' ? 'Somente com anexo' : 'Somente sem anexo'),
  revisado: (v) => (v === 'true' ? 'Somente revisados' : 'Somente não revisados'),
  pendencia_documentacao: (v) => (v === 'true' ? 'Com pendência de documentação' : 'Sem pendência de documentação'),
  conflito: (v) => (v === 'true' ? 'Com conflito em algum campo' : 'Sem conflito'),
  status_indice: (v) => `Índice: ${ROTULO_STATUS[v] ?? v}`,
  status_confidencialidade: (v) => `Confidencialidade: ${ROTULO_STATUS[v] ?? v}`,
  status_lgpd: (v) => `LGPD: ${ROTULO_STATUS[v] ?? v}`,
  status_vigencia: (v) => `Vigência: ${ROTULO_STATUS[v] ?? v}`,
}

function Seletor({
  rotulo,
  nome,
  valor,
  opcoes,
  mudar,
}: {
  rotulo: string
  nome: string
  valor: string
  opcoes: [string, string][]
  mudar: (nome: string, valor: string) => void
}) {
  return (
    <div>
      <label className="mb-1 block text-xs font-medium text-texto-secundario" htmlFor={`f-${nome}`}>
        {rotulo}
      </label>
      <select id={`f-${nome}`} className="campo" value={valor} onChange={(e) => mudar(nome, e.target.value)}>
        <option value="">Todos</option>
        {opcoes.map(([v, r]) => (
          <option key={v} value={v}>
            {r}
          </option>
        ))}
      </select>
    </div>
  )
}

function Fornecedor({ c }: { c: ContratoResumo }) {
  return (
    <>
      <div className="font-medium">{c.supplier ?? '—'}</div>
      {c.precisa_ocr > 0 && (
        <div className="mt-1">
          <Badge cor="alerta">{plural(c.precisa_ocr, 'anexo não lido', 'anexos não lidos')}</Badge>
        </div>
      )}
    </>
  )
}

function SelosCampos({ a }: { a: AnaliseResumo | null }) {
  const semStatus = !a?.analisado || [a.status_indice, a.status_confidencialidade, a.status_lgpd, a.status_vigencia].every((s) => !s)
  if (!a || semStatus) return <span className="text-xs text-texto-secundario">—</span>
  return (
    <div className="flex gap-1 whitespace-nowrap">
      <SeloStatus status={a.status_indice} campo="Índice" compacto />
      <SeloStatus status={a.status_confidencialidade} campo="Confidencialidade" compacto />
      <SeloStatus status={a.status_lgpd} campo="LGPD" compacto />
      <SeloStatus status={a.status_vigencia} campo="Vigência" compacto />
    </div>
  )
}

function erroDoFiltro(p: URLSearchParams): string | null {
  const dias = p.get('vence_em_dias')
  if (dias !== null && dias !== '' && !(/^\d+$/.test(dias) && Number(dias) <= 36500))
    return '"Vence em até (dias)" deve ser um número inteiro de 0 a 36500.'
  if ((p.get('q') ?? '').length > 200) return 'A busca aceita no máximo 200 caracteres.'
  return null
}

export default function Contratos() {
  const [params, setParams] = useSearchParams()
  const [dados, setDados] = useState<{ total: number; itens: ContratoResumo[] } | null>(null)
  const [opcoes, setOpcoes] = useState<{ status: string[]; procurement_bu: string[] }>({ status: [], procurement_bu: [] })
  const [erro, setErro] = useState<string | null>(null)
  const [carregando, setCarregando] = useState(false)
  const [busca, setBusca] = useState(params.get('q') ?? '')
  const [exportando, setExportando] = useState(false)
  const [filtrosAbertos, setFiltrosAbertos] = useState(() =>
    typeof window === 'undefined' ? true : window.matchMedia('(min-width: 768px)').matches,
  )

  const chave = params.toString()
  const erroFiltro = erroDoFiltro(new URLSearchParams(chave))
  useEffect(() => {
    if (erroFiltro) {
      setDados(null)
      return
    }
    setCarregando(true)
    api
      .contratos(new URLSearchParams(chave))
      .then((d) => {
        setDados(d)
        setErro(null)
      })
      .catch((e) => {
        setDados(null)
        setErro(e.message)
      })
      .finally(() => setCarregando(false))
  }, [chave, erroFiltro])

  async function exportar(formato: 'csv' | 'xlsx') {
    setExportando(true)
    try {
      await baixarArquivo(api.urlExportar(params, formato), `contratos.${formato}`)
    } catch (e) {
      setErro((e as Error).message)
    } finally {
      setExportando(false)
    }
  }

  useEffect(() => {
    api.opcoesFiltro().then(setOpcoes).catch(() => {})
  }, [])

  useEffect(() => {
    const t = setTimeout(() => {
      if ((params.get('q') ?? '') !== busca) mudar('q', busca)
    }, 350)
    return () => clearTimeout(t)
  }, [busca])

  function mudar(nome: string, valor: string) {
    const novo = new URLSearchParams(params)
    if (valor) novo.set(nome, valor)
    else novo.delete(nome)
    setParams(novo, { replace: true })
  }

  function limpar() {
    setBusca('')
    setParams(new URLSearchParams(), { replace: true })
  }

  const extras = useMemo(
    () => Object.keys(FILTROS_EXTRAS).filter((k) => params.get(k)).map((k) => [k, FILTROS_EXTRAS[k](params.get(k)!)]),
    [params],
  )
  const temFiltro = Array.from(params.keys()).length > 0
  const qtdFiltros = Array.from(params.keys()).length
  const v = (nome: string) => params.get(nome) ?? ''
  const mensagemErro = erroFiltro ?? erro

  return (
    <div>
      <Titulo
        titulo="Contratos"
        subtitulo={
          dados
            ? temFiltro
              ? `${plural(dados.total, 'contrato')} com os filtros escolhidos`
              : plural(dados.total, 'contrato carregado', 'contratos carregados')
            : undefined
        }
        acoes={
          <div className="flex flex-wrap gap-2">
            <button className="btn-secundario" onClick={() => exportar('csv')} disabled={!!erroFiltro || exportando}>
              Exportar CSV
            </button>
            <button className="btn-secundario" onClick={() => exportar('xlsx')} disabled={!!erroFiltro || exportando}>
              Exportar Excel
            </button>
          </div>
        }
      />

      <section className="cartao mb-6 p-4 sm:p-6">
        <button
          type="button"
          className="mb-1 flex w-full items-center justify-between text-left text-sm font-medium md:hidden"
          onClick={() => setFiltrosAbertos(!filtrosAbertos)}
          aria-expanded={filtrosAbertos}
          aria-controls="painel-filtros"
        >
          <span>Filtros{qtdFiltros > 0 ? ` (${qtdFiltros} ativo${qtdFiltros > 1 ? 's' : ''})` : ''}</span>
          <span className="text-primary-600">{filtrosAbertos ? 'Recolher' : 'Mostrar'}</span>
        </button>
        <div
          id="painel-filtros"
          className={`${filtrosAbertos ? 'grid' : 'hidden'} mt-3 grid-cols-1 gap-4 sm:grid-cols-2 md:mt-0 md:grid lg:grid-cols-4`}
        >
          <div className="sm:col-span-2">
            <label className="mb-1 block text-xs font-medium text-texto-secundario" htmlFor="f-q">
              Busca
            </label>
            <input
              id="f-q"
              className="campo"
              placeholder="Número, fornecedor, CNPJ ou descrição"
              maxLength={200}
              value={busca}
              onChange={(e) => setBusca(e.target.value)}
            />
          </div>
          <Seletor rotulo="BU" nome="bu" valor={v('bu')} opcoes={opcoes.procurement_bu.map((b) => [b, b])} mudar={mudar} />
          <Seletor rotulo="Status" nome="status" valor={v('status')} opcoes={opcoes.status.map((s) => [s, s])} mudar={mudar} />
          <Seletor
            rotulo="Índice de reajuste"
            nome="indice"
            valor={v('indice')}
            opcoes={[
              ['IPCA', 'IPCA'],
              ['IGP-M', 'IGP-M'],
              ['INPC', 'INPC'],
              ['INCC', 'INCC'],
              ['outro', 'Outro'],
              ['nao_encontrado', 'Não encontrado'],
            ]}
            mudar={mudar}
          />
          <Seletor
            rotulo="Confidencialidade"
            nome="confidencialidade"
            valor={v('confidencialidade')}
            opcoes={[
              ['sim', 'Sim'],
              ['nao_encontrado', 'Não encontrada'],
            ]}
            mudar={mudar}
          />
          <Seletor
            rotulo="LGPD"
            nome="lgpd"
            valor={v('lgpd')}
            opcoes={[
              ['sim', 'Menciona'],
              ['nao', 'Não encontrada'],
            ]}
            mudar={mudar}
          />
          <div>
            <label className="mb-1 block text-xs font-medium text-texto-secundario" htmlFor="f-vence">
              Vence em até (dias)
            </label>
            <input
              id="f-vence"
              className="campo"
              type="number"
              min={0}
              max={36500}
              step={1}
              placeholder="ex.: 30"
              value={v('vence_em_dias')}
              onChange={(e) => mudar('vence_em_dias', e.target.value)}
            />
          </div>
          <Seletor
            rotulo="Precisa revisão"
            nome="precisa_revisao"
            valor={v('precisa_revisao')}
            opcoes={[
              ['true', 'Sim (pendente)'],
              ['false', 'Não'],
            ]}
            mudar={mudar}
          />
          <Seletor
            rotulo="Divergência de vigência"
            nome="divergencia"
            valor={v('divergencia')}
            opcoes={[
              ['true', 'Sim'],
              ['false', 'Não'],
            ]}
            mudar={mudar}
          />
          <Seletor
            rotulo="Pendência de documentação"
            nome="pendencia_documentacao"
            valor={v('pendencia_documentacao')}
            opcoes={[
              ['true', 'Sim'],
              ['false', 'Não'],
            ]}
            mudar={mudar}
          />
          <Seletor rotulo="Status do índice" nome="status_indice" valor={v('status_indice')} opcoes={STATUS_CAMPO} mudar={mudar} />
          <Seletor
            rotulo="Status da confidencialidade"
            nome="status_confidencialidade"
            valor={v('status_confidencialidade')}
            opcoes={STATUS_CAMPO}
            mudar={mudar}
          />
          <Seletor rotulo="Status da LGPD" nome="status_lgpd" valor={v('status_lgpd')} opcoes={STATUS_CAMPO} mudar={mudar} />
          <Seletor rotulo="Status da vigência" nome="status_vigencia" valor={v('status_vigencia')} opcoes={STATUS_CAMPO} mudar={mudar} />
        </div>
        {(extras.length > 0 || temFiltro) && (
          <div className="mt-4 flex flex-wrap items-center gap-2">
            {extras.map(([k, rotulo]) => (
              <button
                key={k}
                className="rounded-full border border-primary-300 bg-primary-50 px-3 py-1 text-xs text-primary-700 hover:bg-primary-100"
                onClick={() => mudar(k, '')}
                aria-label={`Remover filtro: ${rotulo}`}
              >
                {rotulo} ✕
              </button>
            ))}
            {temFiltro && (
              <button className="text-xs text-primary-600 hover:underline" onClick={limpar}>
                Limpar filtros
              </button>
            )}
          </div>
        )}
      </section>

      {mensagemErro && (
        <div className="cartao mb-6 text-sm text-erro" role="alert">
          {mensagemErro}
        </div>
      )}
      {dados && dados.itens.length === 0 && (
        <div className="cartao text-sm text-texto-secundario">
          {temFiltro ? (
            'Nenhum contrato com esses filtros.'
          ) : (
            <>
              Nenhum contrato ainda. Rode uma carga em{' '}
              <Link className="text-primary-600 underline" to="/carga">
                Carga de Contratos
              </Link>
              .
            </>
          )}
        </div>
      )}

      {dados && dados.itens.length > 0 && (
        <div className={carregando ? 'opacity-60 transition' : 'transition'}>
          <ul className="flex flex-col gap-3 md:hidden">
            {dados.itens.map((c) => (
              <li key={c.agreement_header_id}>
                <Link to={`/contratos/${c.agreement_header_id}`} className="cartao block p-4 hover:bg-primary-50">
                  <div className="flex items-start justify-between gap-2">
                    <span className="font-semibold text-primary-700">{c.agreement_number ?? c.agreement_header_id}</span>
                    <BadgeRevisao a={c.analise} />
                  </div>
                  <div className="mt-1 text-sm">
                    <Fornecedor c={c} />
                  </div>
                  <div className="mt-1 text-xs text-texto-secundario">
                    {c.procurement_bu ?? '—'} · {c.status ?? '—'} · fim {dataSimples(c.end_date)} · {dinheiro(c.amount, c.currency)}
                  </div>
                  <div className="mt-3 grid grid-cols-3 gap-2 text-xs">
                    <div>
                      <div className="mb-1 text-texto-secundario">Reajuste</div>
                      <BadgeIndice a={c.analise} />
                    </div>
                    <div>
                      <div className="mb-1 text-texto-secundario">Confidenc.</div>
                      <BadgeConfidencialidade a={c.analise} />
                    </div>
                    <div>
                      <div className="mb-1 text-texto-secundario">LGPD</div>
                      <BadgeLgpd a={c.analise} />
                    </div>
                  </div>
                  <div className="mt-3">
                    <SelosCampos a={c.analise} />
                  </div>
                </Link>
              </li>
            ))}
          </ul>

          <div className="cartao hidden overflow-x-auto p-0 md:block">
            <table className="w-full text-left text-sm">
              <thead className="bg-fundo2 text-xs uppercase text-texto-secundario">
                <tr>
                  <th className="px-3 py-3">Nº</th>
                  <th className="px-3 py-3">Fornecedor</th>
                  <th className="px-3 py-3" title="Status de cada campo: índice, confidencialidade, LGPD e vigência">
                    Campos
                  </th>
                  <th className="px-3 py-3">BU</th>
                  <th className="px-3 py-3">Status</th>
                  <th className="px-3 py-3">Fim vigência</th>
                  <th className="px-3 py-3 text-right">Valor</th>
                  <th className="px-3 py-3">Índice reajuste</th>
                  <th className="px-3 py-3">Confidencialidade</th>
                  <th className="px-3 py-3">LGPD</th>
                  <th className="px-3 py-3">Revisão</th>
                </tr>
              </thead>
              <tbody>
                {dados.itens.map((c) => (
                  <tr key={c.agreement_header_id} className="border-t border-borda align-top hover:bg-primary-50">
                    <td className="px-3 py-3">
                      <Link className="font-medium text-primary-700 hover:underline" to={`/contratos/${c.agreement_header_id}`}>
                        {c.agreement_number ?? c.agreement_header_id}
                      </Link>
                    </td>
                    <td className="px-3 py-3">
                      <Fornecedor c={c} />
                    </td>
                    <td className="px-3 py-3">
                      <SelosCampos a={c.analise} />
                    </td>
                    <td className="px-3 py-3">{c.procurement_bu ?? '—'}</td>
                    <td className="px-3 py-3">{c.status ?? '—'}</td>
                    <td className="whitespace-nowrap px-3 py-3">
                      {dataSimples(c.end_date)}
                      {c.analise?.divergencia_vigencia && (
                        <div className="mt-1">
                          <Badge cor="alerta">PDF diverge</Badge>
                        </div>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-3 py-3 text-right tabular-nums">{dinheiro(c.amount, c.currency)}</td>
                    <td className="px-3 py-3">
                      <BadgeIndice a={c.analise} />
                    </td>
                    <td className="px-3 py-3">
                      <BadgeConfidencialidade a={c.analise} />
                    </td>
                    <td className="px-3 py-3">
                      <BadgeLgpd a={c.analise} />
                    </td>
                    <td className="px-3 py-3">
                      <BadgeRevisao a={c.analise} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {dados.total > dados.itens.length && (
            <p className="mt-3 text-xs text-texto-secundario">
              Mostrando {dados.itens.length} de {dados.total}. Use os filtros ou exporte para ver todos.
            </p>
          )}
        </div>
      )}
    </div>
  )
}
