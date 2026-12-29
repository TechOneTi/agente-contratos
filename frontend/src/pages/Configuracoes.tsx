import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { api, type Config, type InicioLogin, type StatusClaude } from '../api'
import Badge from '../components/Badge'
import { BadgeModoIA } from '../components/BadgesIA'
import Titulo from '../components/Titulo'
import { dataHora } from '../formatos'

function Linha({ rotulo, children }: { rotulo: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap justify-between gap-2 border-b border-borda py-3 text-sm last:border-0">
      <span className="text-texto-secundario">{rotulo}</span>
      <span className="min-w-0 break-all text-right font-medium">{children}</span>
    </div>
  )
}

const simNao = (v: boolean) => (v ? <Badge cor="sucesso">configurado</Badge> : <Badge cor="alerta">não configurado</Badge>)

function ConexaoClaude({ modo }: { modo: string }) {
  const [status, setStatus] = useState<StatusClaude | null>(null)
  const [login, setLogin] = useState<InicioLogin | null>(null)
  const [codigo, setCodigo] = useState('')
  const [ocupado, setOcupado] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; texto: string } | null>(null)

  const atualizar = useCallback(async () => {
    try {
      const s = await api.statusClaude()
      setStatus(s)
      if (s.conectado) setLogin(null)
      return s
    } catch (e) {
      setMsg({ ok: false, texto: (e as Error).message })
      return null
    }
  }, [])

  useEffect(() => {
    atualizar()
  }, [atualizar])

  useEffect(() => {
    if (!login) return
    const t = setInterval(async () => {
      const s = await atualizar()
      if (s?.conectado) setMsg({ ok: true, texto: 'Claude conectado.' })
    }, 3000)
    return () => clearInterval(t)
  }, [login, atualizar])

  async function conectar() {
    setOcupado(true)
    setMsg(null)
    try {
      setLogin(await api.iniciarLoginClaude())
      setCodigo('')
    } catch (e) {
      setMsg({ ok: false, texto: (e as Error).message })
    } finally {
      setOcupado(false)
    }
  }

  async function enviarCodigo(e: FormEvent) {
    e.preventDefault()
    if (!codigo.trim()) return
    setOcupado(true)
    setMsg(null)
    try {
      setStatus(await api.enviarCodigoClaude(codigo.trim()))
      setLogin(null)
      setMsg({ ok: true, texto: 'Claude conectado.' })
    } catch (e) {
      setMsg({ ok: false, texto: (e as Error).message })
    } finally {
      setCodigo('')
      setOcupado(false)
    }
  }

  async function cancelarLogin() {
    setOcupado(true)
    setMsg(null)
    try {
      setStatus(await api.cancelarLoginClaude())
      setLogin(null)
      setCodigo('')
      setMsg({ ok: true, texto: 'Conexão cancelada.' })
    } catch (e) {
      setMsg({ ok: false, texto: (e as Error).message })
    } finally {
      setOcupado(false)
    }
  }

  async function desconectar() {
    if (!window.confirm('Desconectar o Claude desta aplicação? As análises no modo cli vão parar de funcionar até conectar de novo.')) return
    setOcupado(true)
    setMsg(null)
    try {
      setStatus(await api.desconectarClaude())
      setMsg({ ok: true, texto: 'Claude desconectado.' })
    } catch (e) {
      setMsg({ ok: false, texto: (e as Error).message })
    } finally {
      setOcupado(false)
    }
  }

  return (
    <section className="cartao mb-6">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">Conexão com o Claude</h2>
        {status &&
          (status.conectado ? <Badge cor="sucesso">Conectado</Badge> : <Badge cor="alerta">Não conectado</Badge>)}
      </div>
      <p className="mb-4 text-sm text-texto-secundario">
        Usada no modo <strong>cli</strong>. O login é o oficial do Claude Code, guardado numa pasta própria desta aplicação
        (separada do seu Claude Code do dia a dia). A aplicação só abre a página da Anthropic e recebe o código; ela não vê
        sua senha.
        {modo !== 'cli' && ' O modo em uso agora não é o cli, então esta conexão não está sendo usada.'}
      </p>

      {status?.erro && <p className="mb-3 rounded-xl bg-red-50 px-3 py-2 text-sm text-red-700">{status.erro}</p>}

      {status?.conectado && (
        <div className="mb-4">
          <Linha rotulo="Conta">{status.email ?? '—'}</Linha>
          <Linha rotulo="Plano">{status.plano ?? '—'}</Linha>
          <Linha rotulo="Método">{status.metodo ?? '—'}</Linha>
          {status.valido_ate && <Linha rotulo="Válido até">{dataHora(status.valido_ate)}</Linha>}
        </div>
      )}

      {login && !status?.conectado && (
        <div className="mb-4 rounded-xl border border-primary-100 bg-primary-50 p-4 text-sm">
          <p className="mb-2 font-medium text-primary-900">1. Abra a página da Anthropic e autorize</p>
          <a className="btn-primario mb-3" href={login.url} target="_blank" rel="noreferrer">
            Abrir página da Anthropic
          </a>
          <p className="mb-1 text-texto-secundario">Permissões pedidas pelo Claude Code:</p>
          <ul className="mb-4 list-disc space-y-0.5 pl-5 text-texto-secundario">
            {login.permissoes.map((p) => (
              <li key={p.escopo}>{p.descricao}</li>
            ))}
          </ul>
          <p className="mb-2 font-medium text-primary-900">2. Se a página mostrar um código, cole aqui</p>
          <p className="mb-2 text-xs text-texto-secundario">
            Neste computador o login costuma terminar sozinho (esta tela confere a cada 3 segundos).
            {login.url_com_codigo && (
              <>
                {' '}
                Se não terminar,{' '}
                <a className="text-primary-700 underline" href={login.url_com_codigo} target="_blank" rel="noreferrer">
                  abra este outro endereço
                </a>
                , que mostra o código para colar.
              </>
            )}
          </p>
          <form onSubmit={enviarCodigo} className="flex flex-col gap-2 sm:flex-row">
            <input
              className="campo font-mono"
              placeholder="Código mostrado pela Anthropic"
              autoComplete="off"
              spellCheck={false}
              value={codigo}
              onChange={(e) => setCodigo(e.target.value)}
              aria-label="Código de autorização"
            />
            <button type="submit" className="btn-primario shrink-0" disabled={ocupado || !codigo.trim()}>
              Enviar código
            </button>
          </form>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3">
        {!status?.conectado && (
          <button className="btn-primario" onClick={conectar} disabled={ocupado}>
            {login ? 'Gerar novo link' : 'Conectar ao Claude'}
          </button>
        )}
        {login && !status?.conectado && (
          <button className="btn-secundario" onClick={cancelarLogin} disabled={ocupado}>
            Cancelar
          </button>
        )}
        {status?.conectado && (
          <button className="btn-secundario" onClick={desconectar} disabled={ocupado}>
            Desconectar
          </button>
        )}
        <button className="text-sm text-primary-600 hover:underline" onClick={() => atualizar()} disabled={ocupado}>
          Atualizar status
        </button>
        {msg && (
          <span className={`text-sm ${msg.ok ? 'text-emerald-700' : 'text-erro'}`} role="status">
            {msg.texto}
          </span>
        )}
      </div>
    </section>
  )
}

export default function Configuracoes() {
  const [config, setConfig] = useState<Config | null>(null)
  const [erro, setErro] = useState<string | null>(null)
  const [testando, setTestando] = useState(false)
  const [resultado, setResultado] = useState<{ ok: boolean; mensagem: string } | null>(null)

  useEffect(() => {
    api.config().then(setConfig).catch((e) => setErro(e.message))
  }, [])

  async function testar() {
    setTestando(true)
    setResultado(null)
    try {
      setResultado(await api.testarConexao())
    } catch (e) {
      setResultado({ ok: false, mensagem: (e as Error).message })
    } finally {
      setTestando(false)
    }
  }

  return (
    <div className="max-w-3xl">
      <Titulo titulo="Configurações" subtitulo="Somente leitura. Para alterar, edite o arquivo .env e reinicie o backend." />
      {erro && <div className="cartao mb-6 text-sm text-erro">{erro}</div>}

      <section className="cartao mb-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-4">
          <h2 className="text-lg font-semibold">Conexão com o Oracle</h2>
          {config?.oracle_mock && <Badge cor="alerta">Modo simulado (dados fictícios)</Badge>}
        </div>
        {config && (
          <div className="mb-4">
            <Linha rotulo="URL base">{config.oracle_base_url || '—'}</Linha>
            <Linha rotulo="Usuário">{simNao(config.oracle_usuario_configurado)}</Linha>
            <Linha rotulo="Senha">{simNao(config.oracle_senha_configurada)}</Linha>
            <Linha rotulo="Downloads simultâneos">{config.oracle_concorrencia}</Linha>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-4">
          <button className="btn-primario" onClick={testar} disabled={testando}>
            {testando ? 'Testando...' : 'Testar conexão'}
          </button>
          {resultado && (
            <div
              className={`rounded-xl px-3 py-2 text-sm ${resultado.ok ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-700'}`}
              role="status"
            >
              {resultado.ok ? '✓ ' : '✕ '}
              {resultado.mensagem}
            </div>
          )}
        </div>
      </section>

      <section className="cartao mb-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-semibold">Inteligência artificial</h2>
          <BadgeModoIA modo={config?.ai_mode} />
        </div>
        {config && (
          <>
            {config.ai_simulado && (
              <p className="mb-3 rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800">
                IA SIMULADA: as respostas vêm de regras simples (ex.: procurar "IPCA" no texto), só para demonstração com
                dados fictícios.
              </p>
            )}
            <Linha rotulo="Modo (AI_MODE)">{config.ai_mode}</Linha>
            <Linha rotulo="Contratos analisados ao mesmo tempo">{config.ai_concorrencia}</Linha>
            <Linha rotulo="Limite de texto por contrato">{config.ai_max_caracteres.toLocaleString('pt-BR')} caracteres</Linha>
            <Linha rotulo="Modelo (modo api)">{config.anthropic_model || '—'}</Linha>
            <Linha rotulo="Chave da API (modo api)">{simNao(config.anthropic_chave_configurada)}</Linha>
            <Linha rotulo="Pasta do login do Claude (modo cli)">{config.claude_config_dir}</Linha>
          </>
        )}
      </section>

      {config && <ConexaoClaude modo={config.ai_mode} />}

      <section className="cartao">
        <h2 className="mb-4 text-lg font-semibold">Armazenamento</h2>
        {config && (
          <>
            <Linha rotulo="Pasta dos PDFs">{config.pdf_dir}</Linha>
            <Linha rotulo="Banco de dados">{config.db_path}</Linha>
          </>
        )}
      </section>
    </div>
  )
}
