import { useCallback } from 'react'
import {
  BrowserRouter,
  Route,
  Routes,
  useNavigate,
} from 'react-router-dom'
import { Dashboard } from './components/Dashboard'
import { AdminWorkspace } from './pages/AdminWorkspace'
import { LandingPage } from './pages/LandingPage'
import { LoginPage } from './pages/LoginPage'
import type { AppRoute } from './types/navigation'
import './App.css'

function AppRoutes() {
  const routerNavigate = useNavigate()
  const navigate = useCallback(
    (destination: AppRoute) => {
      routerNavigate(destination)
      window.scrollTo({ top: 0, behavior: 'smooth' })
    },
    [routerNavigate],
  )

  return (
    <Routes>
      <Route path="/" element={<LandingPage onNavigate={navigate} />} />
      <Route path="/login" element={<LoginPage onNavigate={navigate} />} />
      <Route path="/assistant" element={<Dashboard onNavigate={navigate} />} />
      <Route path="/dashboard" element={<Dashboard onNavigate={navigate} />} />
      <Route path="/admin" element={<AdminWorkspace />}>
        <Route index element={<></>} />
        <Route path="ticket-center" element={<></>} />
        <Route path="analytics" element={<></>} />
        <Route path="human-support" element={<></>} />
        <Route path="knowledge-base" element={<></>} />
        <Route path="historical-resolutions" element={<></>} />
      </Route>
      <Route path="*" element={<LandingPage onNavigate={navigate} />} />
    </Routes>
  )
}

function App() {
  return (
    <BrowserRouter>
      <AppRoutes />
    </BrowserRouter>
  )
}

export default App
