import { useCallback, useEffect, useState, type ChangeEvent } from 'react'
import { Link } from 'react-router-dom'
import { api, type Conferencia as Dados, type Pergunta } from '../api'
import Badge from '../components/Badge'
import { rotuloIndice } from '../components/BadgesIA'
import Titulo from '../components/Titulo'
import { dataSimples, plural } from '../formatos'

type Item = Dados['itens'][number]

const OPCOES: Record<Pergunta, [string, string][]> = {
  indice_reajuste: [
    ['IPCA', 'IPCA'],
    ['IGP-M', 'IGP-M'],
    ['INPC', 'INPC'],
    ['INCC', 'INCC'],
    ['outro', 'Outro'],
    ['nao_encontrado', 'Não tem'],
  ],
  tem_clausula_confidencialidade: [
    ['sim', 'Sim'],
    ['nao_encontrado', 'Não tem'],
  ],
  menciona_lgpd: [
    ['true', 'Sim'],
    ['false', 'Não'],
  ],
  data_fim_vigencia_pdf: [],
}

const PERGUNTAS: { chave: Pergunta; rotulo: string }[] = [
  { chave: 'indice_reajuste', rotulo: 'Índice de reajuste' },
  { chave: 'tem_clausula_confidencialidade', rotulo: 'Confidencialidade' },
  { chave: 'menciona_lgpd', rotulo: 'LGPD' },
  { chave: 'data_fim_vigencia_pdf', rotulo: 'Fim vigência (PDF)' },
]

function textoIA(p: Pergunta, v: string | boolean | null): string {
  if (v === null || v === undefined) return '—'
  if (p === 'indice_reajuste') return rotuloIndice(String(v))
  if (p === 'tem_clausula_confidencialidade') return v === 'sim' ? 'Sim' : 'Não encontrada'
  if (p === 'menciona_lgpd') return v ? 'Sim' : 'Não'
  return v === 'nenhuma' ? 'Sem data' : dataSimples(String(v))
}

function Acerto({ ok }: { ok: boolean | null }) {
  if (ok === null) return <span className="text-xs text-texto-secundario">não conferido</span>
  return ok ? <Badge cor="sucesso">acertou</Badge> : <Badge cor="erro">errou</Badge>
}

function Linha({ item, aoSalvar }: { item: Item; aoSalvar: () => void }) {
  const inicial = () => ({
    indice_reajuste: (item.correto.indice_reajuste as string) ?? '',
    tem_clausula_confidencialidade: (item.correto.tem_clausula_confidencialidade as string) ?? '',
    menciona_lgpd: item.correto.menciona_lgpd === null ? '' : String(item.correto.menciona_lgpd),
    data_fim_vigencia_pdf: (item.correto.data_fim_vigencia_pdf as string) ?? '',
    observacao: item.observacao ?? '',
  })
  const [valores, setValores] = useState(inicial)
  const [estado, setEstado] = useState<'' | 'salvando' | 'salvo' | string>('')

  async function salvar() {
    setEstado('salvando')
    try {
      await api.salvarConferencia(item.agreement_header_id, {
        indice_reajuste: valores.indice_reajuste || null,
        tem_clausula_confidencialidade: valores.tem_clausula_confidencialidade || null,
        menciona_lgpd: valores.menciona_lgpd === '' ? null : valores.menciona_lgpd === 'true',
        data_fim_vigencia_pdf: valores.data_fim_vigencia_pdf || null,
        observacao: valores.observacao || null,
      })
      setEstado('salvo')
      aoSalvar()
    } catch (e) {
      setEstado((e as Error).message)
    }
  }

  const mudar = (campo: string, v: string) => {
    setValores({ ...valores, [campo]: v })
    setEstado('')
  }

  return (
    <div className="cartao p-4">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <Link to={`/contratos/${item.agreement_header_id}`} className="font-semibold text-primary-700 hover:underline">
          {item.agreement_number ?? item.agreement_header_id}
        </Link>
        <span className="text-xs text-texto-secundario">{item.supplier ?? '—'}</span>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {PERGUNTAS.map(({ chave, rotulo }) => (
          <div key={chave} className="rounded-xl border border-borda p-3">
            <div className="mb-1 text-xs font-medium text-texto-secundario">{rotulo}</div>
            <div className="mb-2 text-sm">
              IA: <strong>{textoIA(chave, item.ia[chave])}</strong>
            </div>
            <label className="sr-only" htmlFor={`c-${item.agreement_header_id}-${chave}`}>
              Resposta correta: {rotulo}
            </label>
            {chave === 'data_fim_vigencia_pdf' ? (
              <input
                id={`c-${item.agreement_header_id}-${chave}`}
                className="campo"
                placeholder='AAAA-MM-DD ou "nenhuma"'
                value={valores.data_fim_vigencia_pdf}
                onChange={(e) => mudar(chave, e.target.value)}
              />
            ) : (
              <select
                id={`c-${item.agreement_header_id}-${chave}`}
                className="campo"
                value={valores[chave]}
                onChange={(e) => mudar(chave, e.target.value)}
              >
                <option value="">Correto: (não conferido)</option>
                {OPCOES[chave].map(([v, r]) => (
                  <option key={v} value={v}>
                    Correto: {r}
                  </option>
                ))}
              </select>
            )}
            <div className="mt-2">
              <Acerto ok={item.acertos[chave]} />
            </div>
          </div>
        ))}
      </div>
      <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
        <input
          className="campo"
          placeholder="Observação (opcional)"
          maxLength={2000}
          value={valores.observacao}
          onChange={(e) => mudar('observacao', e.target.value)}
          aria-label="Observação"
        />
        <button className="btn-primario shrink-0" onClick={salvar} disabled={estado === 'salvando'}>
          Salvar
        </button>
        {estado && estado !== 'salvando' && (
          <span className={`text-sm ${estado === 'salvo' ? 'text-emerald-700' : 'text-erro'}`}>{estado === 'salvo' ? 'Salvo.' : estado}</span>
        )}
      </div>
    </div>
  )
}

export default function Conferencia() {
  const [dados, setDados] = useState<Dados | null>(null)
  const [erro, setErro] = useState<string | null>(null)
  const [importacao, setImportacao] = useState<string | null>(null)

  const carregar = useCallback(() => {
    api.conferencia().then(setDados).catch((e) => setErro(e.message))
  }, [])
  useEffect(carregar, [carregar])

  async function importar(e: ChangeEvent<HTMLInputElement>) {
    const arquivo = e.target.files?.[0]
    e.target.value = ''
    if (!arquivo) return
    setImportacao('Importando...')
    try {
      const r = await api.importarConferencia(await arquivo.text())
      setImportacao(
        plural(r.gravados, 'contrato atualizado', 'contratos atualizados') +
          (r.sem_alteracao ? `; ${r.sem_alteracao} sem alteração (células em branco mantêm o que estava salvo).` : '.'),
      )
      carregar()
    } catch (err) {
      setImportacao((err as Error).message)
    }
  }

  return (
    <div className="max-w-6xl">
      <Titulo
        titulo="Conferência da IA"
        subtitulo="Informe a resposta correta de cada contrato para medir o acerto da IA por pergunta."
        acoes={
          <div className="flex flex-wrap gap-2">
            <a className="btn-secundario" href={api.urlExportarConferencia}>
              Exportar CSV
            </a>
            <label className="btn-secundario cursor-pointer">
              Importar CSV
              <input type="file" accept=".csv,text/csv" className="sr-only" onChange={importar} />
            </label>
          </div>
        }
      />
      {importacao && <p className="mb-4 rounded-xl bg-primary-50 px-4 py-3 text-sm text-primary-900">{importacao}</p>}
      {erro && <div className="cartao mb-6 text-sm text-erro">{erro}</div>}

      {dados && (
        <>
          <div className="mb-6 grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
            {dados.resumo.map((r) => (
              <div key={r.pergunta} className="rounded-xl border border-borda bg-white p-4 shadow-sm">
                <div className="text-xs font-medium text-texto-secundario sm:text-sm">{r.rotulo}</div>
                <div className="mt-2 text-2xl font-semibold tabular-nums text-primary-700 sm:text-3xl">
                  {r.percentual === null ? '—' : `${r.percentual.toLocaleString('pt-BR')}%`}
                </div>
                <div className="mt-1 text-xs text-texto-secundario">
                  {r.acertos} de {plural(r.conferidos, 'conferido')}
                </div>
              </div>
            ))}
          </div>
          <p className="mb-4 text-xs text-texto-secundario">
            O % considera só os contratos em que a pergunta foi conferida. Também dá para exportar o CSV, preencher as colunas
            CORRETO_* numa planilha e importar de volta.
          </p>
          {dados.itens.length === 0 ? (
            <div className="cartao text-sm text-texto-secundario">Nenhum contrato analisado ainda.</div>
          ) : (
            <div className="flex flex-col gap-4">
              {dados.itens.map((i) => (
                <Linha key={i.agreement_header_id} item={i} aoSalvar={carregar} />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}
