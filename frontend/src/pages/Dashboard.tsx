import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, type Dashboard as DadosDashboard } from '../api'
import { BadgeModoIA, rotuloIndice } from '../components/BadgesIA'
import Titulo from '../components/Titulo'
import { dataSimples, dinheiro } from '../formatos'

const COR_BARRA = '#8B5CF6'
const COR_GRADE = '#E5E7EB'
const COR_EIXO = '#6B7280'
const MESES = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']

function rotuloMes(aaaamm: string) {
  const [a, m] = aaaamm.split('-')
  return `${MESES[Number(m) - 1]}/${a.slice(2)}`
}

function Cartao({ rotulo, valor, para, destaque }: { rotulo: string; valor: number; para: string; destaque?: boolean }) {
  return (
    <Link
      to={para}
      className="group rounded-xl border border-borda bg-white p-4 shadow-sm transition hover:border-primary-300 hover:bg-primary-50 focus:outline-none focus:ring-2 focus:ring-primary-300 sm:p-5"
    >
      <div className="text-xs font-medium text-texto-secundario sm:text-sm">{rotulo}</div>
      <div className={`mt-2 text-2xl font-semibold tabular-nums sm:text-3xl ${destaque ? 'text-primary-700' : 'text-texto'}`}>
        {valor.toLocaleString('pt-BR')}
      </div>
      <div className="mt-1 text-xs text-primary-600 opacity-0 transition group-hover:opacity-100">Ver lista →</div>
    </Link>
  )
}

function DicaGrafico({ active, payload, label, formatarRotulo }: {
  active?: boolean
  payload?: { value: number }[]
  label?: string
  formatarRotulo: (v: string) => string
}) {
  if (!active || !payload?.length || label === undefined) return null
  const n = payload[0].value
  return (
    <div className="rounded-xl border border-borda bg-white px-3 py-2 text-xs shadow-sm">
      <div className="font-medium text-texto">{formatarRotulo(label)}</div>
      <div className="text-texto-secundario">
        {n} contrato{n === 1 ? '' : 's'}
      </div>
    </div>
  )
}

function GraficoBarras({
  dados,
  chave,
  formatarRotulo,
  rotuloEixo,
  aoClicar,
}: {
  dados: { total: number }[]
  chave: string
  formatarRotulo: (v: string) => string
  rotuloEixo?: (v: string) => string
  aoClicar?: (rotulo: string) => void
}) {
  return (
    <div className="h-64 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={dados} margin={{ top: 8, right: 8, left: -16, bottom: 0 }} barCategoryGap="25%">
          <CartesianGrid vertical={false} stroke={COR_GRADE} />
          <XAxis
            dataKey={chave}
            tickFormatter={rotuloEixo ?? formatarRotulo}
            tick={{ fill: COR_EIXO, fontSize: 11 }}
            axisLine={{ stroke: COR_GRADE }}
            tickLine={false}
            interval={0}
          />
          <YAxis allowDecimals={false} tick={{ fill: COR_EIXO, fontSize: 11 }} axisLine={false} tickLine={false} />
          <Tooltip cursor={{ fill: '#F5F3FF' }} content={<DicaGrafico formatarRotulo={formatarRotulo} />} />
          <Bar
            dataKey="total"
            fill={COR_BARRA}
            radius={[4, 4, 0, 0]}
            maxBarSize={48}
            cursor={aoClicar ? 'pointer' : undefined}
            onClick={aoClicar ? (d) => aoClicar(String((d as unknown as Record<string, unknown>)[chave])) : undefined}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

export default function Dashboard() {
  const [d, setD] = useState<DadosDashboard | null>(null)
  const [erro, setErro] = useState<string | null>(null)
  const [modoIA, setModoIA] = useState<string | undefined>()
  const navegar = useNavigate()

  useEffect(() => {
    api.dashboard().then(setD).catch((e) => setErro(e.message))
    api.motorIA().then((m) => setModoIA(m.ai_mode)).catch(() => {})
  }, [])

  if (erro) return <div className="cartao text-sm text-erro">{erro}</div>
  if (!d) return <p className="text-sm text-texto-secundario">Carregando...</p>

  const c = d.cards
  const indicesSemZero = d.por_indice.filter((x) => x.total > 0)
  return (
    <div className="max-w-6xl">
      <Titulo
        titulo="Dashboard"
        subtitulo={`Situação dos contratos carregados · hoje: ${dataSimples(d.hoje)}`}
        acoes={modoIA === 'mock' ? <BadgeModoIA modo={modoIA} /> : undefined}
      />
      {modoIA === 'mock' && (
        <p className="-mt-4 mb-6 text-xs text-amber-800">
          Os números de reajuste, confidencialidade e revisão vêm da IA SIMULADA (regras simples), só para demonstração.
        </p>
      )}

      <div className="mb-6 grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-3">
        <Cartao rotulo="Total de contratos" valor={c.total} para="/contratos" />
        <Cartao rotulo="Com anexo" valor={c.com_anexo} para="/contratos?com_anexo=true" />
        <Cartao rotulo="Analisados" valor={c.analisados} para="/contratos?analisado=true" />
        <Cartao rotulo="Vencem em 30 dias" valor={c.vencem_30_dias} para="/contratos?vence_em_dias=30" destaque />
        <Cartao rotulo="Reajuste IPCA" valor={c.reajuste_ipca} para="/contratos?indice=IPCA" />
        <Cartao
          rotulo="Sem confidencialidade encontrada"
          valor={c.sem_confidencialidade}
          para="/contratos?confidencialidade=nao_encontrado"
        />
        <Cartao
          rotulo="Revisão (IA em dúvida)"
          valor={c.revisao_ia_duvida}
          para="/contratos?precisa_revisao=true&pendencia_documentacao=false"
          destaque
        />
        <Cartao rotulo="Pendência de documentação" valor={c.pendencia_documentacao} para="/contratos?pendencia_documentacao=true" destaque />
        <Cartao rotulo="Conflitos" valor={c.conflitos} para="/contratos?conflito=true" destaque />
      </div>

      <div className="mb-6 grid gap-6 lg:grid-cols-2">
        <section className="cartao p-4 sm:p-6">
          <h2 className="text-base font-semibold">Contratos por índice de reajuste</h2>
          <p className="mb-4 text-xs text-texto-secundario">Somente contratos analisados pela IA. Clique numa barra para ver a lista.</p>
          {indicesSemZero.length === 0 ? (
            <p className="py-10 text-center text-sm text-texto-secundario">Nenhum contrato analisado ainda.</p>
          ) : (
            <GraficoBarras
              dados={d.por_indice}
              chave="indice"
              formatarRotulo={rotuloIndice}
              rotuloEixo={(v) => (v === 'nao_encontrado' ? 'Não enc.' : rotuloIndice(v))}
              aoClicar={(indice) => navegar(`/contratos?indice=${encodeURIComponent(indice)}`)}
            />
          )}
        </section>
        <section className="cartao p-4 sm:p-6">
          <h2 className="text-base font-semibold">Vencimentos por mês</h2>
          <p className="mb-4 text-xs text-texto-secundario">
            Próximos 6 meses, pelo fim de vigência do ERP (sem IA). Clique numa barra para ver a lista.
          </p>
          <GraficoBarras
            dados={d.vencimentos_por_mes}
            chave="mes"
            formatarRotulo={rotuloMes}
            aoClicar={(mes) => navegar(`/contratos?vence_mes=${encodeURIComponent(mes)}`)}
          />
        </section>
      </div>

      <section className="cartao p-4 sm:p-6">
        <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-base font-semibold">Vencem nos próximos 30 dias</h2>
          <Link to="/contratos?vence_em_dias=30" className="text-sm text-primary-600 hover:underline">
            Ver na lista
          </Link>
        </div>
        <p className="-mt-3 mb-4 text-xs text-texto-secundario">Pelo fim de vigência do ERP (EndDate), sem IA.</p>
        {d.vencem_30_dias.length === 0 ? (
          <p className="text-sm text-texto-secundario">Nenhum contrato vence nos próximos 30 dias.</p>
        ) : (
          <ul className="divide-y divide-borda">
            {d.vencem_30_dias.map((v) => (
              <li key={v.agreement_header_id}>
                <Link
                  to={`/contratos/${v.agreement_header_id}`}
                  className="-mx-2 flex flex-wrap items-center justify-between gap-2 rounded-xl px-2 py-3 hover:bg-primary-50"
                >
                  <div className="min-w-0">
                    <div className="font-medium text-primary-700">{v.agreement_number ?? v.agreement_header_id}</div>
                    <div className="truncate text-xs text-texto-secundario">
                      {v.supplier ?? '—'} · {v.procurement_bu ?? '—'}
                    </div>
                  </div>
                  <div className="text-right text-sm">
                    <div className="font-medium">
                      {dataSimples(v.end_date)}{' '}
                      <span className="text-xs text-amber-700">
                        ({v.dias_restantes === 0 ? 'hoje' : `em ${v.dias_restantes} dia${v.dias_restantes === 1 ? '' : 's'}`})
                      </span>
                    </div>
                    <div className="text-xs text-texto-secundario">{dinheiro(v.amount, v.currency)}</div>
                  </div>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
