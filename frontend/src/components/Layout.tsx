import { useEffect, useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import ChatFlutuante from './ChatFlutuante'

export const MENU = [
  { para: '/', rotulo: 'Dashboard' },
  { para: '/contratos', rotulo: 'Contratos' },
  { para: '/carga', rotulo: 'Carga de Contratos' },
  { para: '/analise', rotulo: 'Análise com IA' },
  { para: '/conferencia', rotulo: 'Conferência (piloto)' },
  { para: '/configuracoes', rotulo: 'Configurações' },
]

function Logo() {
  return (
    <div className="flex items-center gap-2">
      <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-primary-600 text-sm font-bold text-white">AC</span>
      <span className="text-base font-semibold text-primary-900">Análise de Contratos</span>
    </div>
  )
}

function Menu() {
  return (
    <nav className="flex flex-col gap-1 px-3">
      {MENU.map((item) => (
        <NavLink
          key={item.para}
          to={item.para}
          end={item.para === '/'}
          className={({ isActive }) =>
            `rounded-xl px-3 py-2 text-sm transition ${
              isActive ? 'bg-primary-100 font-medium text-primary-700' : 'text-texto-secundario hover:bg-primary-50 hover:text-texto'
            }`
          }
        >
          {item.rotulo}
        </NavLink>
      ))}
    </nav>
  )
}

export default function Layout() {
  const [aberto, setAberto] = useState(false)
  const local = useLocation()
  useEffect(() => setAberto(false), [local.pathname])

  return (
    <div className="min-h-screen bg-white md:flex">
      <header className="flex items-center justify-between border-b border-borda bg-fundo2 px-4 py-3 md:hidden">
        <Logo />
        <button
          className="rounded-xl border border-borda bg-white px-3 py-1.5 text-sm text-texto"
          onClick={() => setAberto(!aberto)}
          aria-expanded={aberto}
          aria-controls="menu-celular"
        >
          {aberto ? 'Fechar' : 'Menu'}
        </button>
      </header>
      {aberto && (
        <div id="menu-celular" className="border-b border-borda bg-fundo2 pb-3 shadow-sm md:hidden">
          <Menu />
        </div>
      )}

      <aside className="hidden w-64 shrink-0 flex-col border-r border-borda bg-fundo2 md:flex md:min-h-screen">
        <div className="px-6 py-6">
          <Logo />
        </div>
        <Menu />
        <div className="mt-auto px-6 py-4 text-xs text-texto-secundario">VGTECH · piloto</div>
      </aside>
      <main className="min-w-0 flex-1 px-4 py-6 sm:px-6 md:px-8 md:py-8">
        <Outlet />
      </main>
      <ChatFlutuante />
    </div>
  )
}
