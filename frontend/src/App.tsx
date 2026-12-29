import { Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import Titulo from './components/Titulo'
import Analise from './pages/Analise'
import Carga from './pages/Carga'
import Conferencia from './pages/Conferencia'
import Configuracoes from './pages/Configuracoes'
import ContratoDetalhe from './pages/ContratoDetalhe'
import Contratos from './pages/Contratos'
import Dashboard from './pages/Dashboard'

function NaoEncontrada() {
  return (
    <div>
      <Titulo titulo="Página não encontrada" />
    </div>
  )
}

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Dashboard />} />
        <Route path="contratos" element={<Contratos />} />
        <Route path="contratos/:id" element={<ContratoDetalhe />} />
        <Route path="carga" element={<Carga />} />
        <Route path="analise" element={<Analise />} />
        <Route path="conferencia" element={<Conferencia />} />
        <Route path="configuracoes" element={<Configuracoes />} />
        <Route path="*" element={<NaoEncontrada />} />
      </Route>
    </Routes>
  )
}
