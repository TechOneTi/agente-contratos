export type StatusJob = 'pendente' | 'rodando' | 'pausado' | 'concluido' | 'erro' | 'cancelado'

export const STATUS_EM_ANDAMENTO: ReadonlyArray<StatusJob> = ['pendente', 'rodando', 'pausado']

export interface Job {
  id: number
  tipo: string
  status: StatusJob
  parametros: Record<string, unknown>
  total: number
  processados: number
  sucesso: number
  erros: number
  sem_ia?: number
  etapa_atual: string | null
  retomar_em?: string | null
  iniciado_em: string | null
  finalizado_em: string | null
  ultimas_linhas_log: string[]
}

export type EventoJob = Pick<
  Job,
  | 'id'
  | 'status'
  | 'etapa_atual'
  | 'retomar_em'
  | 'total'
  | 'processados'
  | 'sucesso'
  | 'erros'
  | 'sem_ia'
  | 'ultimas_linhas_log'
>

export interface ParametrosCarga {
  limite_contratos: number | null
  somente_com_principal: boolean
  numero: string | null
  status: string[]
  procurement_bu: string | null
}

export interface Config {
  oracle_mock: boolean
  oracle_base_url: string
  oracle_usuario_configurado: boolean
  oracle_senha_configurada: boolean
  oracle_concorrencia: number
  ai_mode: 'cli' | 'api' | 'mock'
  anthropic_model: string
  anthropic_chave_configurada: boolean
  ai_simulado: boolean
  ai_concorrencia: number
  ai_max_caracteres: number
  claude_config_dir: string
  pdf_dir: string
  db_path: string
}

export interface Contrato {
  agreement_header_id: number
  agreement_number: string | null
  procurement_bu: string | null
  supplier: string | null
  supplier_cnpj: string | null
  status: string | null
  status_code: string | null
  start_date: string | null
  end_date: string | null
  amount: string | null
  currency: string | null
  released_amount: string | null
  description: string | null
  revision_number: number | null
  buyer: string | null
  has_attachments: boolean
  oracle_last_update: string | null
  synced_at: string | null
}

export type Indice = 'IPCA' | 'IGP-M' | 'INPC' | 'INCC' | 'outro' | 'nao_encontrado'

export type StatusCampo = 'confirmado' | 'ausente' | 'indeterminado' | 'conflito'

export interface AnaliseResumo {
  analisado: boolean
  indice_reajuste: Indice | null
  periodicidade_reajuste: string | null
  tem_clausula_confidencialidade: 'sim' | 'nao_encontrado' | null
  menciona_lgpd: boolean | null
  data_fim_vigencia_pdf: string | null
  divergencia_vigencia: boolean | null
  confianca: 'alta' | 'media' | 'baixa' | null
  precisa_revisao: boolean | null
  revisado_por_humano: boolean
  modelo_usado: string | null
  analisado_em: string | null
  ultimo_erro: string | null
  ultimo_erro_em: string | null
  motivo_sem_analise: string | null
  status_indice: StatusCampo | null
  status_confidencialidade: StatusCampo | null
  status_lgpd: StatusCampo | null
  status_vigencia: StatusCampo | null
  vigencia_tipo: string | null
  vigencia_calculada: boolean | null
  cobertura: 'completa' | 'incompleta' | null
  motivos_cobertura: string[] | null
  pendencia_documentacao: boolean | null
  motivos_revisao: string[] | null
}

export type CampoTela = 'indice' | 'confidencialidade' | 'lgpd' | 'vigencia'

export interface CampoEvidencia {
  campo: CampoTela
  status: StatusCampo | null
  valor: string | null
  motivos: string[]
  documento: string | null
  pagina: number | null
  attached_document_id: number | null
  file_name: string | null
  trecho: string | null
  origem_pagina: string | null
  confianca_pagina: number | null
  segunda_passada: boolean
}

export interface LeituraAnexo {
  paginas: number
  paginas_ocr: number
  confianca_media_ocr: number | null
  paginas_baixa_confianca: number
}

export interface PaginaTexto {
  numero: number
  origem: string
  confianca_ocr: number | null
  caracteres: number
  alertas: string[]
  texto: string
}

export interface AnaliseCompleta extends AnaliseResumo {
  trecho_reajuste: string | null
  trecho_confidencialidade: string | null
  trecho_lgpd: string | null
  resumo: string | null
  observacao_revisao: string | null
  revisado_em: string | null
  avisos: string[]
  raw_json: string | null
}

export interface ContratoResumo extends Contrato {
  anexos: number
  baixados: number
  precisa_ocr: number
  analise: AnaliseResumo | null
}

export interface Alerta {
  tipo: string
  nivel: 'alerta' | 'erro' | 'info'
  mensagem: string
  motivos?: string[]
}

export interface Dashboard {
  hoje: string
  cards: {
    total: number
    com_anexo: number
    analisados: number
    vencem_30_dias: number
    reajuste_ipca: number
    sem_confidencialidade: number
    precisam_revisao: number
    revisao_ia_duvida: number
    pendencia_documentacao: number
    conflitos: number
  }
  por_indice: { indice: Indice; total: number }[]
  vencimentos_por_mes: { mes: string; total: number }[]
  vencem_30_dias: {
    agreement_header_id: number
    agreement_number: string | null
    supplier: string | null
    procurement_bu: string | null
    end_date: string
    dias_restantes: number
    amount: string | null
    currency: string | null
    indice_reajuste: Indice | null
  }[]
}

export interface ParametrosAnalise {
  somente_nao_analisados: boolean
  ids: number[] | null
  limite: number | null
  somente_desatualizados?: boolean
}

export interface ContagemDesatualizados {
  total: number
  por_motivo: { prompt: number; leitura: number; documentos: number }
  revisados_fora: number
}

export interface MotorIA {
  ai_mode: 'cli' | 'api' | 'mock'
  simulado: boolean
  modelo: string | null
  concorrencia: number
  max_caracteres: number
}

export interface StatusClaude {
  conectado: boolean
  metodo: string | null
  plano: string | null
  email: string | null
  valido_ate: string | null
  aguardando_codigo: boolean
  erro?: string
  ai_mode?: string
}

export interface InicioLogin {
  url: string
  url_com_codigo: string | null
  automatico: boolean
  permissoes: { escopo: string; descricao: string }[]
}

export type Pergunta = 'indice_reajuste' | 'tem_clausula_confidencialidade' | 'menciona_lgpd' | 'data_fim_vigencia_pdf'

export interface Conferencia {
  itens: {
    agreement_header_id: number
    agreement_number: string | null
    supplier: string | null
    ia: Record<Pergunta, string | boolean | null>
    correto: Record<Pergunta, string | boolean | null>
    acertos: Record<Pergunta, boolean | null>
    observacao: string | null
  }[]
  resumo: { pergunta: Pergunta; rotulo: string; conferidos: number; acertos: number; percentual: number | null }[]
}

export type TextoStatus =
  | 'ok'
  | 'vazio_precisa_ocr'
  | 'ilegivel_precisa_ocr'
  | 'imagem_precisa_ocr'
  | 'nao_suportado'
  | 'erro'

export const STATUS_NAO_LIDOS: ReadonlyArray<string> = [
  'vazio_precisa_ocr',
  'ilegivel_precisa_ocr',
  'imagem_precisa_ocr',
  'nao_suportado',
  'erro',
]

export interface Anexo {
  attached_document_id: number
  file_name: string | null
  datatype_code: string | null
  content_type: string | null
  file_length: number | null
  category: string | null
  categoria: string | null
  versao_contrato: number | null
  oracle_creation_date: string | null
  download_status: 'pendente' | 'baixado' | 'erro' | 'ignorado'
  download_error: string | null
  paginas: number | null
  texto_status: TextoStatus | null
  tem_arquivo: boolean
  texto_extraido?: string | null
  leitura?: LeituraAnexo | null
}

export interface ContratoDetalhe extends Contrato {
  anexos: Anexo[]
  analise: AnaliseCompleta | null
  alertas: Alerta[]
  campos: CampoEvidencia[]
}

export interface TurnoChat {
  papel: 'usuario' | 'assistente'
  texto: string
}

export interface CitacaoChat {
  documento: string
  attached_document_id: number
  file_name: string
  pagina: number
  trecho: string
  verificada: boolean
  pagina_encontrada: number
}

export interface ContratoCitado {
  agreement_header_id: number
  agreement_number: string | null
  supplier: string | null
}

export interface RespostaChat {
  escopo: 'contrato' | 'carteira'
  resposta: string
  citacoes: CitacaoChat[]
  contratos: ContratoCitado[]
  avisos: string[]
  modelo: string
  simulado: boolean
}

export class ErroApi extends Error {
  status: number
  constructor(mensagem: string, status: number) {
    super(mensagem)
    this.status = status
  }
}

const NOMES_CAMPOS: Record<string, string> = {
  vence_em_dias: 'Vence em até (dias)',
  q: 'Busca',
  data_fim_vigencia_pdf: 'Fim de vigência',
  limite: 'Limite',
  limite_contratos: 'Limite de contratos',
  ids: 'IDs',
  observacao: 'Observação',
}

function mensagemValidacao(detalhes: { loc?: (string | number)[]; msg?: string }[]): string {
  const partes = detalhes.slice(0, 3).map((d) => {
    const campo = String(d.loc?.[d.loc.length - 1] ?? '')
    const msg = (d.msg ?? '').replace(/^Value error, /, '')
    return `${NOMES_CAMPOS[campo] ?? campo}: ${msg}`
  })
  return `Valor inválido — ${partes.join('; ')}`
}

async function requisicao<T>(caminho: string, init?: RequestInit): Promise<T> {
  let resp: Response
  try {
    resp = await fetch(caminho, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    })
  } catch {
    throw new ErroApi('Não foi possível falar com o servidor. Verifique se o backend está rodando.', 0)
  }
  if (!resp.ok) {
    let mensagem = `Erro ${resp.status}`
    try {
      const corpo = await resp.json()
      if (typeof corpo.detail === 'string') mensagem = corpo.detail
      else if (Array.isArray(corpo.detail)) mensagem = mensagemValidacao(corpo.detail)
    } catch {
    }
    throw new ErroApi(mensagem, resp.status)
  }
  return resp.json() as Promise<T>
}

export async function baixarArquivo(url: string, nomePadrao: string): Promise<void> {
  let resp: Response
  try {
    resp = await fetch(url)
  } catch {
    throw new ErroApi('Não foi possível falar com o servidor. Verifique se o backend está rodando.', 0)
  }
  if (!resp.ok) {
    let mensagem = `Erro ${resp.status}`
    try {
      const corpo = await resp.json()
      if (typeof corpo.detail === 'string') mensagem = corpo.detail
      else if (Array.isArray(corpo.detail)) mensagem = mensagemValidacao(corpo.detail)
    } catch {
    }
    throw new ErroApi(mensagem, resp.status)
  }
  const nome = /filename="([^"]+)"/.exec(resp.headers.get('Content-Disposition') ?? '')?.[1] ?? nomePadrao
  const link = document.createElement('a')
  link.href = URL.createObjectURL(await resp.blob())
  link.download = nome
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000)
}

export const api = {
  config: () => requisicao<Config>('/api/config'),
  testarConexao: () =>
    requisicao<{ ok: boolean; mensagem: string; total_contratos?: number }>('/api/oracle/teste-conexao', { method: 'POST' }),
  jobs: (tipo?: string) => requisicao<Job[]>(`/api/jobs${tipo ? `?tipo=${encodeURIComponent(tipo)}` : ''}`),
  job: (id: number) => requisicao<Job>(`/api/jobs/${id}`),
  iniciarCarga: (p: ParametrosCarga) =>
    requisicao<{ id: number }>('/api/jobs/carga', { method: 'POST', body: JSON.stringify(p) }),
  cancelarJob: (id: number) => requisicao<{ ok: boolean }>(`/api/jobs/${id}/cancelar`, { method: 'POST' }),
  contratos: (filtros: URLSearchParams) =>
    requisicao<{ total: number; itens: ContratoResumo[] }>(`/api/contratos?${filtros.toString()}`),
  urlExportar: (filtros: URLSearchParams, formato: 'csv' | 'xlsx') => {
    const p = new URLSearchParams(filtros)
    p.set('formato', formato)
    return `/api/contratos/exportar?${p.toString()}`
  },
  dashboard: () => requisicao<Dashboard>('/api/dashboard'),
  motorIA: () => requisicao<MotorIA>('/api/analise/motor'),
  iniciarAnalise: (p: ParametrosAnalise) =>
    requisicao<{ id: number }>('/api/jobs/analise', { method: 'POST', body: JSON.stringify(p) }),
  desatualizados: () => requisicao<ContagemDesatualizados>('/api/jobs/analise/desatualizados'),
  marcarRevisao: (id: number, revisado: boolean, observacao: string | null) =>
    requisicao<AnaliseCompleta>(`/api/contratos/${id}/revisao`, {
      method: 'POST',
      body: JSON.stringify({ revisado, observacao }),
    }),
  statusClaude: () => requisicao<StatusClaude>('/api/claude/status'),
  iniciarLoginClaude: () => requisicao<InicioLogin>('/api/claude/login/iniciar', { method: 'POST' }),
  enviarCodigoClaude: (codigo: string) =>
    requisicao<StatusClaude>('/api/claude/login/codigo', { method: 'POST', body: JSON.stringify({ codigo }) }),
  cancelarLoginClaude: () => requisicao<StatusClaude>('/api/claude/login/cancelar', { method: 'POST' }),
  desconectarClaude: () => requisicao<StatusClaude>('/api/claude/logout', { method: 'POST' }),
  conferencia: () => requisicao<Conferencia>('/api/conferencia'),
  salvarConferencia: (id: number, dados: Record<string, unknown>) =>
    requisicao<{ ok: boolean }>(`/api/conferencia/${id}`, { method: 'PUT', body: JSON.stringify(dados) }),
  importarConferencia: (csv: string) =>
    requisicao<{ gravados: number; sem_alteracao: number; erros: string[] }>('/api/conferencia/importar', {
      method: 'POST',
      body: JSON.stringify({ csv }),
    }),
  urlExportarConferencia: '/api/conferencia/exportar',
  contrato: (id: string) => requisicao<ContratoDetalhe>(`/api/contratos/${encodeURIComponent(id)}`),
  opcoesFiltro: () => requisicao<{ status: string[]; procurement_bu: string[] }>('/api/contratos/opcoes-filtro'),
  urlStream: (id: number) => `/api/jobs/${id}/stream`,
  urlArquivo: (docId: number) => `/api/anexos/${docId}/arquivo`,
  urlArquivoNaPagina: (docId: number, pagina: number) => `/api/anexos/${docId}/arquivo#page=${pagina}`,
  paginasAnexo: (docId: number) => requisicao<PaginaTexto[]>(`/api/anexos/${docId}/paginas`),
  perguntarChat: (agreementHeaderId: number | null, pergunta: string, historico: TurnoChat[]) =>
    requisicao<RespostaChat>('/api/chat', {
      method: 'POST',
      body: JSON.stringify({ agreement_header_id: agreementHeaderId, pergunta, historico }),
    }),
}
