import { Fragment, lazy, Suspense, useEffect, useState } from 'react'
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom'
import Login from './pages/Login'
import { useAuthToken } from './hooks/useAuthToken'
import { useUser } from './hooks/useUser'
const MiniaturePrototype = lazy(() => import('./pages/MiniaturePrototype'))
const Home = lazy(() => import('./pages/Home'))
const ModuleStudio = lazy(() => import('./pages/ModuleStudio'))
const CharacterCreate = lazy(() => import('./pages/CharacterCreate'))
const Adventure = lazy(() => import('./pages/Adventure'))
const Combat = lazy(() => import('./pages/Combat'))
const CharacterSheet = lazy(() => import('./pages/CharacterSheet'))
const RoomLobby = lazy(() => import('./pages/RoomLobby'))
const Room = lazy(() => import('./pages/Room'))
const ClassGallery = lazy(() => import('./pages/ClassGallery'))
const SceneArtLibrary = lazy(() => import('./pages/SceneArtLibrary'))
const TokenArtLibrary = lazy(() => import('./pages/TokenArtLibrary'))
const WorldArtLibrary = lazy(() => import('./pages/WorldArtLibrary'))
import AtmosphereBG from './components/AtmosphereBG'
import AudioRuntime from './components/AudioRuntime'

// design v0.10 视觉系统（按依赖顺序加载：tokens 必须最先）
import './styles/tokens.css'
import './styles/ornaments.css'
import './styles/components.css'
import './styles/bg3.css'
import './styles/gamefeel.css'
import './styles/juice.css'
import './styles/create.css'
import './styles/tutorial.css'
import './styles/dm-thinking.css'
import './styles/compat.css'
import './styles/ui-completion.css'

// 引入 juice.js 让 JuiceAudio / JuiceShake 挂到 window，
// 方便 DiceRollerOverlay 等非 React 组件直接调用
import './juice'

function readTokenOwner(token) {
  if (!token) return null
  const [header, payload, signature, extra] = token.split('.')
  if (!header || !payload || !signature || extra !== undefined) return null

  try {
    const owner = JSON.parse(atob(payload.replace(/-/g, '+').replace(/_/g, '/')))?.user_id
    return typeof owner === 'string' && owner ? owner : null
  } catch {
    return null
  }
}

function ProtectedRoute({ children }) {
  const token = useAuthToken()
  const { userId } = useUser()
  const [scope, setScope] = useState({ token, generation: 0 })
  const owner = readTokenOwner(token)
  if (!owner) return <Navigate to="/login" replace />

  // Storage changes can arrive separately. The API still validates the credential.
  if (owner !== userId) return <main className="route-loading" role="status">正在同步登录账号…</main>
  if (scope.token !== token) {
    setScope({ token, generation: scope.generation + 1 })
    return null
  }
  return <Fragment key={scope.generation}>{children}</Fragment>
}

/**
 * 不同路由对背景层透明度做微调：
 * - 战斗 / 对话冒险页面：背景较弱（核心交互区，避免分散注意力）
 * - 其他页面：背景全开
 */
function ScenicBackdrop() {
  const { pathname } = useLocation()
  const isCore = pathname.startsWith('/adventure/') || pathname.startsWith('/combat/')
  return (
    <div className="scenic-backdrop" data-core-route={isCore}>
      <AtmosphereBG embers={true} />
    </div>
  )
}

export default function App() {
  // 默认主题：BG3
  useEffect(() => {
    if (!document.body.getAttribute('data-theme')) {
      document.body.setAttribute('data-theme', 'bg3')
    }
  }, [])

  return (
    <BrowserRouter>
      <ScenicBackdrop />
      <AudioRuntime />
      <Suspense fallback={<main className="route-loading" role="status">正在展开冒险卷轴…</main>}><Routes>
        <Route path="/prototype/miniatures" element={<MiniaturePrototype />} />
        <Route path="/login" element={<Login />} />
        <Route path="/" element={<ProtectedRoute><Home /></ProtectedRoute>} />
        <Route path="/studio" element={<ProtectedRoute><ModuleStudio /></ProtectedRoute>} />
        <Route path="/setup/:moduleId" element={<ProtectedRoute><CharacterCreate /></ProtectedRoute>} />
        <Route path="/adventure/:sessionId" element={<ProtectedRoute><Adventure /></ProtectedRoute>} />
        <Route path="/combat/:sessionId" element={<ProtectedRoute><Combat /></ProtectedRoute>} />
        <Route path="/character/:characterId" element={<ProtectedRoute><CharacterSheet /></ProtectedRoute>} />
        <Route path="/gallery" element={<ProtectedRoute><ClassGallery /></ProtectedRoute>} />
        <Route path="/scene-art" element={<ProtectedRoute><SceneArtLibrary /></ProtectedRoute>} />
        <Route path="/token-art" element={<ProtectedRoute><TokenArtLibrary /></ProtectedRoute>} />
        <Route path="/world-art" element={<ProtectedRoute><WorldArtLibrary /></ProtectedRoute>} />
        {/* 多人联机 */}
        <Route path="/lobby" element={<ProtectedRoute><RoomLobby /></ProtectedRoute>} />
        <Route path="/room/:sessionId" element={<ProtectedRoute><Room /></ProtectedRoute>} />
      </Routes></Suspense>
    </BrowserRouter>
  )
}
