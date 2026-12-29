import { useEffect, useState, type FormEvent } from 'react'
import { api, type ParametrosCarga } from '../api'
import { HistoricoJobs, PainelJob, useJobAoVivo } from '../components/Job'
import Titulo from '../components/Titulo'

const STATUS_PADRAO = ['ACTIVE', 'UNDER_AMENDMENT', 'EXPIRED', 'CLOSED']

export default function Carga() {
  const [limite, setLimite] = useState('30')
  const [somentePrincipal, setSomentePrincipal] = useState(true)
  const [numero, setNumero] = useState('')
  const [statusSel, setStatusSel] = useState<string[]>([])
  const [bu, setBu] = useState('')
  const [opcoes, setOpcoes] = useState<{ status: string[]; procurement_bu: string[] }>({ status: [], procurement_bu: [] })
  const [enviando, setEnviando] = useState(false)

  const carregarOpcoes = () => api.opcoesFiltro().then(setOpcoes).catch(() => {})
  const job = useJobAoVivo('carga', carregarOpcoes)

  useEffect(() => {
    carregarOpcoes()
  }, [])

  const listaStatus = Array.from(new Set([...STATUS_PADRAO, ...opcoes.status]))

  async function iniciar(e: FormEvent) {
    e.preventDefault()
    job.setErro(null)
    const n = limite.trim() === '' ? null : Number(limite)
    if (n !== null && (!Number.isInteger(n) || n < 1)) {
      job.setErro('O limite de contratos deve ser um número inteiro maior que zero (ou vazio para todos).')
      return
    }
    const params: ParametrosCarga = {
      limite_contratos: n,
      somente_com_principal: somentePrincipal,
      numero: numero.trim() || null,
      status: statusSel,
      procurement_bu: bu.trim() || null,
    }
    setEnviando(true)
    try {
      const { id } = await api.iniciarCarga(params)
      job.iniciado(id)
    } catch (err) {
      job.setErro((err as Error).message)
    } finally {
      setEnviando(false)
    }
  }

  return (
    <div className="max-w-5xl">
      <Titulo
        titulo="Carga de Contratos"
        subtitulo="Busca os contratos no Oracle (Enterprise Contracts), baixa os documentos e extrai o texto."
      />

      <form onSubmit={iniciar} className="cartao mb-6">
        <div className="grid gap-6 md:grid-cols-2">
          <div>
            <label className="rotulo" htmlFor="limite">
              Limite de contratos
            </label>
            <input
              id="limite"
              className="campo"
              type="number"
              min={1}
              placeholder="vazio = todos"
              value={limite}
              onChange={(e) => setLimite(e.target.value)}
            />
            <p className="mt-1 text-xs text-texto-secundario">Para o piloto, use 30. Deixe vazio para carregar todos.</p>
          </div>
          <div>
            <label className="rotulo" htmlFor="numero">
              Número do contrato
            </label>
            <input
              id="numero"
              className="campo"
              placeholder="vazio = todos"
              maxLength={100}
              value={numero}
              onChange={(e) => setNumero(e.target.value)}
            />
            <p className="mt-1 text-xs text-texto-secundario">Opcional: carrega só este contrato.</p>
          </div>
          <div>
            <label className="rotulo" htmlFor="bu">
              Unidade de negócio (BU)
            </label>
            <input
              id="bu"
              className="campo"
              list="lista-bu"
              placeholder="todas"
              value={bu}
              onChange={(e) => setBu(e.target.value)}
            />
            <datalist id="lista-bu">
              {opcoes.procurement_bu.map((b) => (
                <option key={b} value={b} />
              ))}
            </datalist>
          </div>
          <div>
            <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
              <span className="rotulo mb-0">Status</span>
              <div className="flex gap-3 text-xs">
                <button type="button" className="text-primary-600 hover:underline" onClick={() => setStatusSel(['ACTIVE'])}>
                  Só ACTIVE
                </button>
                <button type="button" className="text-primary-600 hover:underline" onClick={() => setStatusSel([])}>
                  Todos
                </button>
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              {listaStatus.map((s) => {
                const marcado = statusSel.includes(s)
                return (
                  <button
                    type="button"
                    key={s}
                    onClick={() => setStatusSel(marcado ? statusSel.filter((x) => x !== s) : [...statusSel, s])}
                    className={`rounded-full border px-3 py-1 text-xs transition ${
                      marcado
                        ? 'border-primary-600 bg-primary-100 text-primary-700'
                        : 'border-borda bg-white text-texto-secundario hover:bg-primary-50'
                    }`}
                    aria-pressed={marcado}
                  >
                    {s}
                  </button>
                )
              })}
            </div>
            <p className="mt-1 text-xs text-texto-secundario">Nenhum selecionado = todos os status.</p>
          </div>
          <div className="flex items-start gap-2 md:pt-7">
            <input
              id="principal"
              type="checkbox"
              className="mt-0.5 h-4 w-4 accent-primary-600"
              checked={somentePrincipal}
              onChange={(e) => setSomentePrincipal(e.target.checked)}
            />
            <label htmlFor="principal" className="text-sm">
              Somente contratos com documento principal
            </label>
          </div>
        </div>
        <div className="mt-6 flex flex-wrap items-center gap-4">
          <button type="submit" className="btn-primario" disabled={job.rodando || enviando || !!job.erroHistorico}>
            Iniciar carga
          </button>
          {job.erro && <span className="text-sm text-erro">{job.erro}</span>}
        </div>
      </form>

      {job.jobAtual && (
        <PainelJob
          titulo="Carga"
          job={job.jobAtual}
          onCancelar={job.cancelar}
          conexaoPerdida={job.conexaoPerdida}
          onReconectar={job.reconectar}
        />
      )}

      <HistoricoJobs titulo="Histórico de cargas" itens={job.historico} erro={job.erroHistorico} aoTentarDeNovo={job.carregarHistorico} vazio="Nenhuma carga executada ainda." />
    </div>
  )
}
