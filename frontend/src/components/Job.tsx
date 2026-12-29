import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { api, STATUS_EM_ANDAMENTO, type EventoJob, type Job } from '../api'
import { dataHora, duracao } from '../formatos'
import { BadgeStatusJob } from './Badge'

export function useJobAoVivo(tipo: 'carga' | 'analise', aoTerminar?: () => void) {
  const [jobAtual, setJobAtual] = useState<EventoJob | null>(null)
  const [historico, setHistorico] = useState<Job[]>([])
  const [erro, setErro] = useState<string | null>(null)
  const [erroHistorico, setErroHistorico] = useState<string | null>(null)
  const fonteRef = useRef<EventSource | null>(null)
  const [conexaoPerdida, setConexaoPerdida] = useState(false)
  const aoTerminarRef = useRef(aoTerminar)
  aoTerminarRef.current = aoTerminar

  const carregarHistorico = useCallback(async () => {
    try {
      setHistorico(await api.jobs(tipo))
      setErroHistorico(null)
    } catch (e) {
      setErroHistorico((e as Error).message)
    }
  }, [tipo])

  const acompanhar = useCallback(
    (id: number) => {
      fonteRef.current?.close()
      setConexaoPerdida(false)
      const fonte = new EventSource(api.urlStream(id))
      fonteRef.current = fonte
      fonte.onopen = () => setConexaoPerdida(false)
      fonte.onerror = () => {
        setConexaoPerdida(true)
        if (fonte.readyState === EventSource.CLOSED) return
        fonte.close()
      }
      fonte.onmessage = (ev) => {
        setConexaoPerdida(false)
        const dados = JSON.parse(ev.data) as EventoJob
        if (dados && typeof dados.id === 'number') setJobAtual(dados)
      }
      fonte.addEventListener('fim', () => {
        setConexaoPerdida(false)
        fonte.close()
        carregarHistorico()
        aoTerminarRef.current?.()
      })
    },
    [carregarHistorico],
  )

  useEffect(() => {
    carregarHistorico()
    api
      .jobs(tipo)
      .then((jobs) => {
        const ativo = jobs.find((j) => STATUS_EM_ANDAMENTO.includes(j.status))
        if (ativo) acompanhar(ativo.id)
      })
      .catch(() => {})
    return () => fonteRef.current?.close()
  }, [tipo, acompanhar, carregarHistorico])

  const iniciado = useCallback(
    (id: number) => {
      setJobAtual({ id, status: 'rodando', etapa_atual: 'Iniciando', total: 0, processados: 0, sucesso: 0, erros: 0, ultimas_linhas_log: [] })
      acompanhar(id)
      carregarHistorico()
    },
    [acompanhar, carregarHistorico],
  )

  const cancelar = useCallback(async () => {
    if (!jobAtual) return
    try {
      await api.cancelarJob(jobAtual.id)
    } catch (e) {
      setErro((e as Error).message)
    }
  }, [jobAtual])

  const reconectar = useCallback(() => {
    if (jobAtual) acompanhar(jobAtual.id)
    carregarHistorico()
  }, [jobAtual, acompanhar, carregarHistorico])

  const rodando = !!jobAtual && STATUS_EM_ANDAMENTO.includes(jobAtual.status)
  return {
    jobAtual, historico, erro, setErro, rodando, iniciado, cancelar, erroHistorico, carregarHistorico,
    conexaoPerdida, reconectar,
  }
}

export function PainelJob({
  titulo,
  job,
  onCancelar,
  conexaoPerdida = false,
  onReconectar,
  mostrarSemIA = false,
}: {
  titulo: string
  job: EventoJob
  onCancelar: () => void
  conexaoPerdida?: boolean
  onReconectar?: () => void
  mostrarSemIA?: boolean
}) {
  const logRef = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [job.ultimas_linhas_log])

  const rodando = STATUS_EM_ANDAMENTO.includes(job.status) && !conexaoPerdida
  const pct = job.total > 0 ? Math.round((job.processados / job.total) * 100) : 0
  return (
    <section className="cartao mb-6">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <h2 className="text-lg font-semibold">
            {titulo} #{job.id}
          </h2>
          <BadgeStatusJob status={conexaoPerdida ? 'sem_conexao' : job.status} />
        </div>
        {rodando && (
          <button className="btn-secundario" onClick={onCancelar}>
            Cancelar
          </button>
        )}
      </div>
      {conexaoPerdida && (
        <div className="mb-3 flex flex-wrap items-center gap-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700" role="alert">
          Conexão com o servidor perdida. O andamento abaixo pode estar desatualizado.
          {onReconectar && (
            <button className="font-medium underline" onClick={onReconectar}>
              Reconectar
            </button>
          )}
        </div>
      )}
      <p className="mb-2 text-sm text-texto-secundario">{job.etapa_atual}</p>
      <div
        className="mb-2 h-3 w-full overflow-hidden rounded-full bg-primary-50"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
      >
        {job.total > 0 ? (
          <div className="h-full rounded-full bg-primary-500 transition-all duration-300" style={{ width: `${pct}%` }} />
        ) : rodando ? (
          <div className="h-full w-1/3 animate-pulse rounded-full bg-primary-300" />
        ) : null}
      </div>
      <div className="mb-4 flex flex-wrap gap-x-6 gap-y-1 text-sm">
        <span>
          Processados: <strong>{job.processados}</strong> / {job.total || '—'} {job.total > 0 && `(${pct}%)`}
        </span>
        <span className="text-emerald-700">
          Sucesso: <strong>{job.sucesso}</strong>
        </span>
        {(mostrarSemIA || (job.sem_ia ?? 0) > 0) && (
          <span className="text-amber-700" title="Verificados sem chamar a IA (sem anexo ou sem texto legível): precisam de revisão">
            Sem IA: <strong>{job.sem_ia ?? 0}</strong>
          </span>
        )}
        <span className="text-red-700">
          Erros: <strong>{job.erros}</strong>
        </span>
      </div>
      <div
        ref={logRef}
        className="h-64 overflow-y-auto break-words rounded-xl border border-borda bg-fundo2 p-4 font-mono text-xs leading-relaxed text-texto"
      >
        {job.ultimas_linhas_log.length === 0 ? (
          <span className="text-texto-secundario">Aguardando log...</span>
        ) : (
          job.ultimas_linhas_log.map((l, i) => <div key={i}>{l}</div>)
        )}
      </div>
    </section>
  )
}

function LogDoJob({ id }: { id: number }) {
  const [linhas, setLinhas] = useState<string[] | null>(null)
  const [erro, setErro] = useState<string | null>(null)
  useEffect(() => {
    api
      .job(id)
      .then((j) => setLinhas(j.ultimas_linhas_log))
      .catch((e) => setErro(e.message))
  }, [id])
  return (
    <div className="max-h-64 overflow-y-auto break-words rounded-xl border border-borda bg-fundo2 p-3 font-mono text-xs leading-relaxed">
      {erro ? <span className="text-erro">{erro}</span> : linhas === null ? 'Carregando...' : linhas.length === 0 ? 'Sem log.' : linhas.map((l, i) => <div key={i}>{l}</div>)}
    </div>
  )
}

export function HistoricoJobs({
  titulo,
  itens,
  vazio,
  erro,
  aoTentarDeNovo,
  mostrarSemIA = false,
}: {
  titulo: string
  itens: Job[]
  vazio: string
  erro?: string | null
  aoTentarDeNovo?: () => void
  mostrarSemIA?: boolean
}) {
  const [aberto, setAberto] = useState<number | null>(null)
  return (
    <section className="cartao">
      <h2 className="mb-1 text-lg font-semibold">{titulo}</h2>
      <p className="mb-4 text-xs text-texto-secundario">Clique numa linha para ver o log daquele job.</p>
      {erro ? (
        <div className="flex flex-wrap items-center gap-3 rounded-xl bg-red-50 px-3 py-2 text-sm text-red-700" role="alert">
          Não foi possível carregar o histórico: {erro}
          {aoTentarDeNovo && (
            <button className="font-medium underline" onClick={aoTentarDeNovo}>
              Tentar de novo
            </button>
          )}
        </div>
      ) : itens.length === 0 ? (
        <p className="text-sm text-texto-secundario">{vazio}</p>
      ) : (
        <div className="-mx-6 overflow-x-auto px-6">
          <table className="w-full min-w-[560px] text-left text-sm">
            <thead className="text-xs uppercase text-texto-secundario">
              <tr className="border-b border-borda">
                <th className="py-2 pr-4">#</th>
                <th className="py-2 pr-4">Início</th>
                <th className="py-2 pr-4">Duração</th>
                <th className="py-2 pr-4">Total</th>
                <th className="py-2 pr-4">Sucesso</th>
                {mostrarSemIA && <th className="py-2 pr-4">Sem IA</th>}
                <th className="py-2 pr-4">Erros</th>
                <th className="py-2 pr-4">Status</th>
                <th className="py-2 pr-4">Detalhe</th>
              </tr>
            </thead>
            <tbody>
              {itens.map((j) => (
                <Fragment key={j.id}>
                <tr
                  className="cursor-pointer border-b border-borda last:border-0 hover:bg-primary-50"
                  onClick={() => setAberto(aberto === j.id ? null : j.id)}
                  aria-expanded={aberto === j.id}
                >
                  <td className="py-2 pr-4">{j.id}</td>
                  <td className="py-2 pr-4">{dataHora(j.iniciado_em)}</td>
                  <td className="py-2 pr-4">{duracao(j.iniciado_em, j.finalizado_em)}</td>
                  <td className="py-2 pr-4">{j.total}</td>
                  <td className="py-2 pr-4">{j.sucesso}</td>
                  {mostrarSemIA && <td className="py-2 pr-4">{j.sem_ia ?? 0}</td>}
                  <td className="py-2 pr-4">{j.erros}</td>
                  <td className="py-2 pr-4">
                    <BadgeStatusJob status={j.etapa_atual?.startsWith('Interrompido') ? 'interrompido' : j.status} />
                  </td>
                  <td className="py-2 pr-4 text-xs text-texto-secundario">
                    {j.status === 'concluido' && j.etapa_atual === 'Concluído' ? '' : j.etapa_atual}
                  </td>
                </tr>
                {aberto === j.id && (
                  <tr>
                    <td colSpan={9} className="pb-3">
                      <LogDoJob id={j.id} />
                    </td>
                  </tr>
                )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
