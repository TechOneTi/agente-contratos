import type { ReactNode } from 'react'

export default function Titulo({ titulo, subtitulo, acoes }: { titulo: string; subtitulo?: string; acoes?: ReactNode }) {
  return (
    <div className="mb-8 flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 className="text-2xl font-semibold text-primary-900">{titulo}</h1>
        {subtitulo && <p className="mt-1 text-sm text-texto-secundario">{subtitulo}</p>}
      </div>
      {acoes}
    </div>
  )
}
