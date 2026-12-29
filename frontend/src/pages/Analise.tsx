import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { api, type ContagemDesatualizados, type MotorIA, type StatusClaude } from '../api'
import { BadgeModoIA } from '../components/BadgesIA'
import { HistoricoJobs, PainelJob, useJobAoVivo } from '../components/Job'
import Titulo from '../components/Titulo'

function lerLimite(texto: string): number | null | undefined {
  if (texto.trim() === '') return null
  const n = Number(texto)
  return Number.isInteger(n) && n >= 1 ? n : undefined
}

export default function Analise() {
  const [somenteNaoAnalisados, setSomenteNaoAnalisados] = useState(true)
  const [limite, setLimite] = useState('')
  const [ids, setIds] = useState('')
  const [motor, setMotor] = useState<MotorIA | null>(null)
  const [claude, setClaude] = useState<StatusClaude | null>(null)
  const [enviando, setEnviando] = useState(false)
  const [contagem, setContagem] = useState<ContagemDesatualizados | null>(null)
  const carregarContagem = useCallback(() => {
    api
      .desatualizados()
      .then(setContagem)
      .catch(() => setContagem(null))
  }, [])
  const job = useJobAoVivo('analise', carregarContagem)

  useEffect(() => {
    api
      .motorIA()
      .then((m) => {
        setMotor(m)
        if (m.ai_mode === 'cli') api.statusClaude().then(setClaude).catch(() => {})
      })
      .catch((e) => job.setErro(e.message))
    carregarContagem()
  }, [])

  async function iniciar(e: FormEvent) {
    e.preventDefault()
    job.setErro(null)
    const n = lerLimite(limite)
    if (n === undefined) {
      job.setErro('O limite deve ser um número inteiro maior que zero (ou vazio para todos).')
      return
    }
    const listaIds = ids
      .split(/[\s,;]+/)
      .map((x) => x.trim())
      .filter(Boolean)
    if (listaIds.some((x) => !/^\d+$/.test(x))) {
      job.setErro('Os IDs devem ser números (AgreementHeaderId), separados por vírgula ou espaço.')
      return
    }
    setEnviando(true)
    try {
      const { id } = await api.iniciarAnalise({
        somente_nao_analisados: somenteNaoAnalisados,
        ids: listaIds.length ? listaIds.map(Number) : null,
        limite: n,
      })
      job.iniciado(id)
    } catch (err) {
      job.setErro((err as Error).message)
    } finally {
      setEnviando(false)
    }
  }

  async function reanalisarDesatualizados() {
    job.setErro(null)
    const n = lerLimite(limite)
    if (n === undefined) {
      job.setErro('O limite deve ser um número inteiro maior que zero (ou vazio para todos).')
      return
    }
    setEnviando(true)
    try {
      const { id } = await api.iniciarAnalise({
        somente_nao_analisados: false,
        somente_desatualizados: true,
        ids: null,
        limite: n,
      })
      job.iniciado(id)
    } catch (err) {
      job.setErro((err as Error).message)
    } finally {
      setEnviando(false)
    }
  }

  const precisaConectar = motor?.ai_mode === 'cli' && claude !== null && !claude.conectado

  return (
    <div className="max-w-5xl">
      <Titulo
        titulo="Análise com IA"
        subtitulo="Lê o texto dos anexos de cada contrato e responde: índice de reajuste, confidencialidade, LGPD e vigência."
        acoes={<BadgeModoIA modo={motor?.ai_mode} />}
      />

      {motor?.simulado && (
        <div className="mb-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
          <strong>IA simulada.</strong> As respostas são geradas por regras simples de busca no texto (ex.: procura
          "IPCA"), só para demonstrar o fluxo com dados fictícios. Não é o Claude.
        </div>
      )}
      {precisaConectar && (
        <div className="mb-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
          O Claude não está conectado.{' '}
          <Link to="/configuracoes" className="font-medium underline">
            Conecte o Claude em Configurações
          </Link>{' '}
          antes de iniciar a análise.
        </div>
      )}

      <form onSubmit={iniciar} className="cartao mb-6">
        <div className="grid gap-6 md:grid-cols-2">
          <div>
            <label className="rotulo" htmlFor="limite-analise">
              Limite de contratos
            </label>
            <input
              id="limite-analise"
              className="campo"
              type="number"
              min={1}
              placeholder="vazio = todos"
              value={limite}
              onChange={(e) => setLimite(e.target.value)}
            />
          </div>
          <div>
            <label className="rotulo" htmlFor="ids">
              Somente estes contratos (opcional)
            </label>
            <input
              id="ids"
              className="campo"
              placeholder="AgreementHeaderId, separados por vírgula"
              value={ids}
              onChange={(e) => setIds(e.target.value)}
            />
          </div>
          <div className="flex items-start gap-2">
            <input
              id="nao-analisados"
              type="checkbox"
              className="mt-0.5 h-4 w-4 accent-primary-600"
              checked={somenteNaoAnalisados}
              onChange={(e) => setSomenteNaoAnalisados(e.target.checked)}
            />
            <label htmlFor="nao-analisados" className="text-sm">
              Somente contratos ainda não analisados
              <span className="block text-xs text-texto-secundario">Desmarque para analisar de novo os já analisados.</span>
            </label>
          </div>
          {motor && (
            <div className="text-xs text-texto-secundario md:text-right">
              {motor.concorrencia === 1 ? '1 contrato por vez' : `${motor.concorrencia} contratos ao mesmo tempo`}
              {motor.modelo && ` · modelo ${motor.modelo}`} · até {motor.max_caracteres.toLocaleString('pt-BR')} caracteres
              por contrato
            </div>
          )}
        </div>
        <div className="mt-6 flex flex-wrap items-center gap-4">
          <button type="submit" className="btn-primario" disabled={job.rodando || enviando || !!job.erroHistorico}>
            Iniciar análise
          </button>
          <button
            type="button"
            className="btn-secundario"
            onClick={reanalisarDesatualizados}
            disabled={!contagem || contagem.total === 0 || job.rodando || enviando || !!job.erroHistorico}
          >
            Reanalisar desatualizados ({contagem ? contagem.total : '…'})
          </button>
          {job.erro && <span className="text-sm text-erro">{job.erro}</span>}
        </div>
        {contagem && (
          <p className="mt-3 text-xs text-texto-secundario">
            Desatualizadas (prompt, leitura ou documentos mudaram):{' '}
            {`prompt: ${contagem.por_motivo.prompt} · leitura: ${contagem.por_motivo.leitura} · documentos: ${contagem.por_motivo.documentos}`}.
            {contagem.revisados_fora > 0 &&
              ` ${contagem.revisados_fora} ${contagem.revisados_fora === 1 ? 'revisada por pessoa não entra' : 'revisadas por pessoa não entram'}.`}
          </p>
        )}
      </form>

      {job.jobAtual && (
        <PainelJob
          titulo="Análise"
          job={job.jobAtual}
          onCancelar={job.cancelar}
          conexaoPerdida={job.conexaoPerdida}
          onReconectar={job.reconectar}
          mostrarSemIA
        />
      )}

      <HistoricoJobs titulo="Histórico de análises" itens={job.historico} mostrarSemIA erro={job.erroHistorico} aoTentarDeNovo={job.carregarHistorico} vazio="Nenhuma análise executada ainda." />
    </div>
  )
}
