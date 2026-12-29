import type { ReactNode } from 'react'

type Cor = 'roxo' | 'sucesso' | 'alerta' | 'erro' | 'neutro'

const cores: Record<Cor, string> = {
  roxo: 'bg-primary-100 text-primary-700',
  sucesso: 'bg-emerald-50 text-sucesso ring-1 ring-inset ring-emerald-200',
  alerta: 'bg-amber-50 text-amber-700 ring-1 ring-inset ring-amber-200',
  erro: 'bg-red-50 text-erro ring-1 ring-inset ring-red-200',
  neutro: 'bg-gray-100 text-texto-secundario',
}

export default function Badge({ cor = 'neutro', children }: { cor?: Cor; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${cores[cor]}`}>
      {children}
    </span>
  )
}

export function BadgeStatusJob({ status }: { status: string }) {
  const mapa: Record<string, [Cor, string]> = {
    pendente: ['neutro', 'Pendente'],
    rodando: ['roxo', 'Rodando'],
    pausado: ['alerta', 'Pausado'],
    concluido: ['sucesso', 'Concluído'],
    erro: ['erro', 'Erro'],
    cancelado: ['alerta', 'Cancelado'],
    interrompido: ['erro', 'Interrompido'],
    sem_conexao: ['erro', 'Sem conexão'],
  }
  const [cor, texto] = mapa[status] ?? ['neutro', status]
  return <Badge cor={cor}>{texto}</Badge>
}
