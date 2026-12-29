import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { Link, useMatch } from 'react-router-dom'
import { api, ErroApi, type CitacaoChat, type RespostaChat, type TurnoChat } from '../api'

const MENSAGENS_NO_HISTORICO = 20
const TEXTO_MAXIMO = 8000

type Mensagem = {
  papel: 'usuario' | 'assistente'
  texto: string
  resposta?: RespostaChat
}

const SUGESTOES_CONTRATO = [
  'Do que trata este contrato?',
  'Há incidência de impostos? Quais?',
  'Qual o índice de reajuste e quando ele se aplica?',
  'Quais multas e penalidades estão previstas?',
  'Quando termina a vigência e como funciona a renovação?',
]

const SUGESTOES_CARTEIRA = [
  'Quantos contratos vencem nos próximos 90 dias?',
  'Quais contratos usam IPCA?',
  'Quais contratos não têm cláusula de confidencialidade?',
  'Quais contratos precisam de revisão?',
  'Resuma a carteira por fornecedor.',
]

function chaveDaConversa(idContrato: string | null): string {
  return idContrato ? `chat:${idContrato}` : 'chat:carteira'
}

function carregar(chave: string): Mensagem[] {
  try {
    const bruto = sessionStorage.getItem(chave)
    const lidas = bruto ? (JSON.parse(bruto) as unknown) : []
    return Array.isArray(lidas) ? (lidas as Mensagem[]) : []
  } catch {
    return []
  }
}

function guardar(chave: string, mensagens: Mensagem[]) {
  try {
    sessionStorage.setItem(chave, JSON.stringify(mensagens))
  } catch {
  }
}

function Negrito({ texto }: { texto: string }) {
  return (
    <>
      {texto.split(/(\*\*[^*]+\*\*)/).map((parte, i) =>
        parte.length > 4 && parte.startsWith('**') && parte.endsWith('**') ? (
          <strong key={i}>{parte.slice(2, -2)}</strong>
        ) : (
          <span key={i}>{parte}</span>
        ),
      )}
    </>
  )
}

function Markdown({ texto }: { texto: string }) {
  const blocos: ReactNode[] = []
  let paragrafo: string[] = []
  let itens: string[] = []
  const fecharParagrafo = () => {
    if (paragrafo.length) {
      blocos.push(
        <p key={blocos.length}>
          <Negrito texto={paragrafo.join(' ')} />
        </p>,
      )
      paragrafo = []
    }
  }
  const fecharLista = () => {
    if (itens.length) {
      blocos.push(
        <ul key={blocos.length} className="list-disc space-y-1 pl-5">
          {itens.map((item, i) => (
            <li key={i}>
              <Negrito texto={item} />
            </li>
          ))}
        </ul>,
      )
      itens = []
    }
  }
  for (const linha of texto.split('\n')) {
    const limpa = linha.trim()
    const item = /^[-*]\s+(.*)$/.exec(limpa)
    if (!limpa) {
      fecharParagrafo()
      fecharLista()
    } else if (item) {
      fecharParagrafo()
      itens.push(item[1])
    } else {
      fecharLista()
      paragrafo.push(limpa)
    }
  }
  fecharParagrafo()
  fecharLista()
  return <div className="space-y-2 text-sm">{blocos}</div>
}

function Citacoes({ citacoes }: { citacoes: CitacaoChat[] }) {
  const [aberta, setAberta] = useState<number | null>(null)
  if (citacoes.length === 0) return null
  return (
    <div className="mt-3 space-y-2">
      <div className="text-xs font-medium text-texto-secundario">Fontes</div>
      <div className="flex flex-wrap gap-2">
        {citacoes.map((c, i) => (
          <button
            key={i}
            type="button"
            onClick={() => setAberta(aberta === i ? null : i)}
            aria-expanded={aberta === i}
            className={`rounded-full border bg-white px-2 py-0.5 text-xs ${
              c.verificada ? 'border-sucesso text-sucesso' : 'border-alerta text-alerta'
            }`}
          >
            {c.verificada ? '✓' : '⚠'} {c.documento} · p. {c.pagina} · {c.verificada ? 'conferida' : 'não conferida'}
          </button>
        ))}
      </div>
      {aberta !== null && <DetalheCitacao citacao={citacoes[aberta]} />}
    </div>
  )
}

function DetalheCitacao({ citacao }: { citacao: CitacaoChat }) {
  const ehPdf = citacao.file_name.toLowerCase().endsWith('.pdf')
  const link = api.urlArquivo(citacao.attached_document_id) + (ehPdf ? `#page=${citacao.pagina_encontrada}` : '')
  return (
    <div className="rounded-xl border border-borda bg-fundo2 p-3 text-xs">
      <div className="mb-1 font-medium text-texto">{citacao.file_name}</div>
      <p className="whitespace-pre-wrap text-texto">“{citacao.trecho}”</p>
      {!citacao.verificada && (
        <p className="mt-2 text-alerta">Este trecho não foi encontrado no texto lido: confira no documento.</p>
      )}
      {citacao.pagina_encontrada !== citacao.pagina && (
        <p className="mt-1 text-texto-secundario">Encontrado na página {citacao.pagina_encontrada}.</p>
      )}
      <a
        href={link}
        target="_blank"
        rel="noopener noreferrer"
        className="mt-2 inline-block text-primary-700 underline"
      >
        Abrir documento{ehPdf ? ` na página ${citacao.pagina_encontrada}` : ''}
      </a>
    </div>
  )
}

function Balao({ mensagem }: { mensagem: Mensagem }) {
  const usuario = mensagem.papel === 'usuario'
  const resposta = mensagem.resposta
  return (
    <div className={usuario ? 'flex justify-end' : 'flex justify-start'}>
      <div
        className={`max-w-[90%] rounded-2xl px-3 py-2 ${
          usuario ? 'bg-primary-600 text-white' : 'bg-white text-texto ring-1 ring-borda'
        }`}
      >
        {usuario ? (
          <p className="whitespace-pre-wrap text-sm">{mensagem.texto}</p>
        ) : (
          <Markdown texto={mensagem.texto} />
        )}
        {resposta && (
          <>
            <Citacoes citacoes={resposta.citacoes} />
            {resposta.contratos.length > 0 && (
              <div className="mt-3 flex flex-wrap gap-2 text-xs">
                <span className="text-texto-secundario">Contratos:</span>
                {resposta.contratos.map((c) => (
                  <Link
                    key={c.agreement_header_id}
                    to={`/contratos/${c.agreement_header_id}`}
                    className="text-primary-700 underline"
                  >
                    {c.agreement_number ?? c.agreement_header_id}
                  </Link>
                ))}
              </div>
            )}
            {resposta.avisos.length > 0 && (
              <ul className="mt-3 list-none space-y-1 text-xs text-alerta">
                {resposta.avisos.map((aviso, i) => (
                  <li key={i}>{aviso}</li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>
    </div>
  )
}

type DadosContrato = { numero: string | null; fornecedor: string | null }

function PainelChat({ idContrato, onFechar }: { idContrato: string | null; onFechar: () => void }) {
  const chave = chaveDaConversa(idContrato)
  const [mensagens, setMensagens] = useState<Mensagem[]>(() => carregar(chave))
  const [pergunta, setPergunta] = useState('')
  const [enviando, setEnviando] = useState(false)
  const [erro, setErro] = useState<string | null>(null)
  const [contrato, setContrato] = useState<DadosContrato | null>(null)
  const fimRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    guardar(chave, mensagens)
  }, [chave, mensagens])

  useEffect(() => {
    fimRef.current?.scrollIntoView({ block: 'end' })
  }, [mensagens, enviando])

  useEffect(() => {
    if (!idContrato) return
    let cancelado = false
    api
      .contrato(idContrato)
      .then((c) => {
        if (!cancelado) setContrato({ numero: c.agreement_number, fornecedor: c.supplier })
      })
      .catch(() => {
        if (!cancelado) setContrato(null)
      })
    return () => {
      cancelado = true
    }
  }, [idContrato])

  async function enviar(texto: string) {
    const limpa = texto.trim()
    if (!limpa || enviando) return
    const idNumerico = idContrato === null ? null : Number(idContrato)
    if (idNumerico !== null && !Number.isInteger(idNumerico)) {
      setErro('Número de contrato inválido.')
      return
    }
    const historico: TurnoChat[] = mensagens
      .slice(-MENSAGENS_NO_HISTORICO)
      .map((m) => ({ papel: m.papel, texto: m.texto.slice(0, TEXTO_MAXIMO) }))
    setMensagens((anteriores) => [...anteriores, { papel: 'usuario', texto: limpa }])
    setPergunta('')
    setErro(null)
    setEnviando(true)
    try {
      const resp = await api.perguntarChat(idNumerico, limpa, historico)
      setMensagens((anteriores) => [...anteriores, { papel: 'assistente', texto: resp.resposta, resposta: resp }])
    } catch (e) {
      setMensagens((anteriores) => anteriores.slice(0, -1))
      setPergunta(limpa)
      setErro(e instanceof ErroApi ? e.message : 'Não foi possível responder agora.')
    } finally {
      setEnviando(false)
    }
  }

  function aoTeclar(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      void enviar(pergunta)
    }
  }

  function limpar() {
    setMensagens([])
    setErro(null)
  }

  const titulo = idContrato ? 'Pergunte ao contrato' : 'Pergunte sobre a carteira'
  const subtitulo = idContrato
    ? contrato
      ? [contrato.numero, contrato.fornecedor].filter(Boolean).join(' · ') || `Contrato ${idContrato}`
      : `Contrato ${idContrato}`
    : 'Todos os contratos da base local'
  const simulado = mensagens.some((m) => m.resposta?.simulado)
  const sugestoes = idContrato ? SUGESTOES_CONTRATO : SUGESTOES_CARTEIRA

  return (
    <section
      role="dialog"
      aria-label={titulo}
      className="fixed bottom-24 right-6 z-40 flex h-[min(40rem,calc(100vh-6rem))] w-[min(28rem,calc(100vw-2rem))] flex-col overflow-hidden rounded-2xl border border-borda bg-white shadow-xl"
    >
      <header className="flex items-start justify-between gap-2 border-b border-borda bg-fundo2 px-4 py-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold text-primary-900">{titulo}</h2>
            {simulado && (
              <span className="rounded-full bg-alerta/20 px-2 py-0.5 text-xs text-alerta">IA simulada</span>
            )}
          </div>
          <p className="truncate text-xs text-texto-secundario">{subtitulo}</p>
        </div>
        <button
          type="button"
          onClick={onFechar}
          aria-label="Fechar chat"
          className="rounded-lg px-2 text-lg leading-none text-texto-secundario hover:bg-primary-50 hover:text-texto"
        >
          ×
        </button>
      </header>

      <div className="flex-1 space-y-4 overflow-y-auto px-4 py-3">
        {mensagens.length === 0 && (
          <div className="space-y-3">
            <p className="text-sm text-texto-secundario">
              Pergunte o que quiser. As respostas vêm dos documentos, com a fonte de cada informação.
            </p>
            <div className="flex flex-col gap-2">
              {sugestoes.map((s) => (
                <button
                  key={s}
                  type="button"
                  disabled={enviando}
                  onClick={() => void enviar(s)}
                  className="rounded-xl border border-borda bg-white px-3 py-2 text-left text-sm hover:bg-primary-50 disabled:opacity-50"
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {mensagens.map((m, i) => (
          <Balao key={i} mensagem={m} />
        ))}
        {enviando && (
          <div className="text-sm text-texto-secundario" role="status">
            Lendo os documentos…
          </div>
        )}
        {erro && (
          <div role="alert" className="rounded-xl border border-erro/30 bg-erro/5 px-3 py-2 text-sm text-erro">
            {erro}
          </div>
        )}
        <div ref={fimRef} />
      </div>

      <footer className="border-t border-borda p-3">
        <div className="flex items-end gap-2">
          <textarea
            value={pergunta}
            onChange={(e) => setPergunta(e.target.value)}
            onKeyDown={aoTeclar}
            rows={2}
            maxLength={2000}
            placeholder="Escreva sua pergunta"
            aria-label="Pergunta"
            className="campo min-h-[2.5rem] flex-1 resize-none"
          />
          <button
            type="button"
            onClick={() => void enviar(pergunta)}
            disabled={enviando || !pergunta.trim()}
            className="btn-primario"
          >
            Enviar
          </button>
        </div>
        <div className="mt-2 flex justify-end">
          <button
            type="button"
            onClick={limpar}
            disabled={enviando || mensagens.length === 0}
            className="text-xs text-texto-secundario underline disabled:opacity-50"
          >
            Limpar conversa
          </button>
        </div>
      </footer>
    </section>
  )
}

export default function ChatFlutuante() {
  const naTelaDoContrato = useMatch('/contratos/:id')
  const idContrato = naTelaDoContrato?.params.id ?? null
  const [aberto, setAberto] = useState(false)

  return (
    <>
      <button
        type="button"
        onClick={() => setAberto(!aberto)}
        aria-label={aberto ? 'Fechar chat' : idContrato ? 'Abrir chat sobre o contrato' : 'Abrir chat sobre a carteira'}
        aria-expanded={aberto}
        className="fixed bottom-6 right-6 z-40 flex h-14 w-14 items-center justify-center rounded-full bg-primary-600 text-white shadow-lg transition hover:bg-primary-700 focus:outline-none focus:ring-2 focus:ring-primary-300"
      >
        {aberto ? (
          <span className="text-2xl leading-none" aria-hidden="true">
            ×
          </span>
        ) : (
          <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
          </svg>
        )}
      </button>
      {aberto && <PainelChat key={chaveDaConversa(idContrato)} idContrato={idContrato} onFechar={() => setAberto(false)} />}
    </>
  )
}
