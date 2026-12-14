import AudioControls from '../components/AudioControls'
import { useState, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { modulesApi, gameApi } from '../api/client'
import { useGameStore } from '../store/gameStore'
import Portrait from '../components/Portrait'
import { classKey } from '../components/Crests'
import { TutorialEntryCard, TutorialHost } from '../components/Tutorial'
import { getTutorialProgress } from '../utils/tutorialProgress'
import { setUser, useUser } from '../hooks/useUser'
import { moduleArtApi } from '../api/moduleArt'
import ModuleArtStudio from '../components/ModuleArtStudio'
import '../styles/home-hub.css'

export default function Home() {
  const navigate = useNavigate()
  const { setSelectedModule, resetGame } = useGameStore()

  const [modules, setModules] = useState([])
  const [starting, setStarting] = useState(false)
  const startingRef = useRef(false)
  const startFirstAdventure = async () => {
    if (startingRef.current) return
    startingRef.current = true
    setStarting(true)
    setHomeActionError('')
    try {
      const module = await modulesApi.starter()
      navigate(`/setup/${module.id}`)
    } catch (error) {
      setHomeActionError(error.message || '入门冒险准备失败，请重试。')
    } finally {
      startingRef.current = false
      setStarting(false)
    }
  }
  const [artCapabilities, setArtCapabilities] = useState(null)
  const [generateArt, setGenerateArt] = useState(false)
  const [artModule, setArtModule] = useState(null)
  const [sessions, setSessions] = useState([])
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState('')
  const [homeActionError, setHomeActionError] = useState('')
  const [homeConfirmAction, setHomeConfirmAction] = useState(null)
  const [tab, setTab] = useState('modules')
  const [loadingModules, setLoadingModules] = useState(true)
  const [loadingSessions, setLoadingSessions] = useState(true)
  const [moduleLoadError, setModuleLoadError] = useState('')
  const [sessionLoadError, setSessionLoadError] = useState('')
  const [reload, setReload] = useState(0)
  const libraryTabRef = useRef(null)
  // Keep the first adventure visible; players can open the guide when needed.
  const [tutorialOpen, setTutorialOpen] = useState(false)
  const tutorialProgress = getTutorialProgress()

  const { displayName } = useUser()

  useEffect(() => {
    let cancelled = false
    moduleArtApi.capabilities().then(value => {
      if (!cancelled) { setArtCapabilities(value); setGenerateArt(value.enabled) }
    }).catch(() => {})
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    resetGame()
    let cancelled = false
    const loadModules = async () => {
      try {
        const data = await modulesApi.list()
        if (!cancelled) { setModules(data); setModuleLoadError('') }
      } catch {
        if (!cancelled) setModuleLoadError('冒险列表暂时没有读到，请重试。已有模组仍会保留。')
      } finally { if (!cancelled) setLoadingModules(false) }
    }
    const loadSessions = async () => {
      try {
        const data = await gameApi.listSessions()
        if (!cancelled) { setSessions(data); setSessionLoadError('') }
      } catch {
        if (!cancelled) setSessionLoadError('存档暂时没有读到，请重试。你的冒险进度仍会保留。')
      } finally { if (!cancelled) setLoadingSessions(false) }
    }

    loadModules()
    loadSessions()
    return () => { cancelled = true }
  }, [resetGame, reload])

  const retryLoad = () => {
    setLoadingModules(true); setLoadingSessions(true)
    setModuleLoadError(''); setSessionLoadError('')
    setReload(value => value + 1)
  }
  const openLibrary = () => {
    setTab('modules')
    libraryTabRef.current?.focus()
    libraryTabRef.current?.scrollIntoView?.({ block: 'start' })
  }
  const resumeSession = session => navigate(session.is_multiplayer
    ? `/room/${session.id}` : `/${session.combat_active ? 'combat' : 'adventure'}/${session.id}`)
  const recentSession = sessions[0]
  const readyCount = modules.filter(m => m.parse_status === 'done').length

  const handleFileUpload = async (e) => {
    const file = e.target.files[0]
    if (!file) return
    setUploading(true); setUploadError(''); setHomeActionError(''); setHomeConfirmAction(null)
    try {
      const result = generateArt ? await modulesApi.upload(file, true) : await modulesApi.upload(file)
      const imported = result.status === 'done' ? await modulesApi.get(result.id) : result
      setModules(prev => [{ ...imported, parse_status: imported.parse_status || result.status, file_type: file.name.split('.').pop() }, ...prev])
      if (result.status !== 'done') pollModuleStatus(result.id)
    } catch (err) { setUploadError(err.message) }
    finally { setUploading(false); e.target.value = '' }
  }

  const fileInputRef = useRef(null)
  const pollIntervalRef = useRef(null)
  useEffect(() => () => { if (pollIntervalRef.current) clearInterval(pollIntervalRef.current) }, [])

  const openUploadPicker = () => {
    fileInputRef.current?.click()
  }

  const handleUploadKeyDown = (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return
    e.preventDefault()
    openUploadPicker()
  }

  const pollModuleStatus = (moduleId) => {
    if (pollIntervalRef.current) clearInterval(pollIntervalRef.current)
    pollIntervalRef.current = setInterval(async () => {
      try {
        const m = await modulesApi.get(moduleId)
        setModules(prev => prev.map(mod => mod.id === moduleId ? { ...mod, ...m } : mod))
        if (m.parse_status === 'done' || m.parse_status === 'failed') {
          clearInterval(pollIntervalRef.current); pollIntervalRef.current = null
        }
      } catch { clearInterval(pollIntervalRef.current); pollIntervalRef.current = null }
    }, 3000)
  }

  const handleDeleteModule = (id, e) => {
    e.stopPropagation()
    setHomeActionError('')
    setHomeConfirmAction({ type: 'delete-module', id })
  }

  const handleDeleteSession = (session, e) => {
    e.stopPropagation()
    if (session.is_multiplayer) {
      navigate(`/room/${session.id}`)
      return
    }
    setHomeActionError('')
    setHomeConfirmAction({ type: 'delete-session', id: session.id })
  }

  const cancelHomeConfirm = () => {
    setHomeConfirmAction(null)
  }

  const confirmHomeAction = async () => {
    const action = homeConfirmAction
    if (!action) return
    setHomeConfirmAction(null)
    setHomeActionError('')
    if (action.type === 'logout') {
      localStorage.removeItem('token')
      setUser(null)
      navigate('/login')
      return
    }

    try {
      if (action.type === 'delete-module') {
        await modulesApi.delete(action.id)
        setModules(prev => prev.filter(m => m.id !== action.id))
      } else if (action.type === 'delete-session') {
        await gameApi.deleteSession(action.id)
        setSessions(prev => prev.filter(s => s.id !== action.id))
      }
    } catch (err) {
      setHomeActionError(err?.message || '操作未完成，请稍后重试。')
    }
  }

  const handleSelectModule = (m, quick = false) => {
    if (m.parse_status !== 'done') return
    setSelectedModule(m)
    navigate(`/setup/${m.id}${quick ? '?mode=quick' : ''}`)
  }

  const handleLogout = () => {
    setHomeActionError('')
    setHomeConfirmAction({ type: 'logout' })
  }

  const isLogoutConfirm = homeConfirmAction?.type === 'logout'
  const homeConfirmTitle = isLogoutConfirm
    ? '退出登录'
    : homeConfirmAction?.type === 'delete-module'
      ? '删除模组'
      : '删除存档'
  const homeConfirmDescription = isLogoutConfirm
    ? '你将返回登录页，当前本地登录状态会被清除。'
    : homeConfirmAction?.type === 'delete-module'
      ? '删除后需要重新上传并解析这个模组。'
      : '删除后无法恢复这个冒险进度。'
  const homeConfirmGroupLabel = isLogoutConfirm ? '退出登录确认操作' : '删除确认操作'
  const homeConfirmSubmitLabel = isLogoutConfirm ? '确认退出' : '确认删除'

  return (
    <main className="home-page" aria-label="冒险者大厅">
      <header className="home-header">
        <div className="home-header-copy">
          <span className="home-brand-mark" aria-hidden="true">✧</span>
          <div><div className="eyebrow">D&D 5E · 2014</div>
            <div className="display-title home-title">冒险者大厅</div></div>
        </div>
        <div className="home-header-actions">
          <AudioControls />
          <button className="btn-ghost" onClick={() => navigate('/lobby')}>☰ 多人房间</button>
          <button className="btn-ghost" onClick={() => setTutorialOpen(true)}>冒险手册</button>
          <button className="btn-ghost" onClick={handleLogout}>⎋ 退出</button>
        </div>
      </header>

      <section className="home-hero" aria-labelledby="home-hero-title">
        <img className="home-hero-art" src="/assets/scene-library-v2/tavern-v1-1280.webp" alt="" fetchPriority="high" />
        <div className="home-hero-copy">
          <p className="home-hero-welcome">欢迎归来，{displayName}</p>
          <h1 id="home-hero-title">炉火未熄，<br />故事正等你续写。</h1>
          <p className="home-hero-description">掷下骰子，说出你的选择。独自启程，或与朋友共赴一场冒险。</p>
          <div className="home-hero-actions">
            {recentSession && !sessionLoadError && !loadingSessions
              ? <button type="button" className="btn-gold" onClick={() => resumeSession(recentSession)}>继续最近冒险 <span aria-hidden="true">→</span></button>
              : <button type="button" className="btn-gold" onClick={openLibrary}>选择冒险 <span aria-hidden="true">→</span></button>}
            <button type="button" className="btn-ghost" onClick={() => navigate('/studio')}>✦ 模组造物主工坊</button>
            <button type="button" className="btn-ghost" onClick={() => navigate('/lobby', { state: { entryMode: 'join' } })}>加入朋友的房间</button>
          </div>
          {recentSession && !sessionLoadError && !loadingSessions && <p className="home-resume-note">上次的旅程 · {recentSession.module_name}</p>}
        </div>
        <span className="home-hero-caption" aria-hidden="true">ADVENTURES AWAIT</span>
      </section>

      <section className="home-starter" aria-label="快速开局">
        <strong>初次冒险 · 雾港最后的灯火</strong>
        <p>无需上传模组，领一份属于你的入门冒险。选择预设角色后可独行或邀请 AI 同伴；和朋友游玩可从模组卡创建房间。</p>
        <button type="button" className="btn-gold" disabled={starting} onClick={startFirstAdventure}>{starting ? '正在准备…' : '开始入门冒险'}</button>
      </section>
      <div className="home-library-heading">
        <div><p className="eyebrow">你的冒险书架</p><h2>下一页，由你决定</h2></div>
        <span className="home-library-count">{loadingModules ? '正在整理书架…' : moduleLoadError ? '等待读取' : `${readyCount} 个冒险已就绪`}</span>
      </div>

      {/* 标签栏 */}
      <div className="home-tabs" role="tablist" aria-label="大厅内容">
        {[
          { key: 'modules', label: '✦ 模组库' },
          { key: 'saves',   label: '❦ 存档档案' },
        ].map(t => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            data-active={tab === t.key ? 'true' : 'false'}
            className="home-tab"
              ref={t.key === 'modules' ? libraryTabRef : null}
            onClick={() => {
              setTab(t.key)
              setHomeActionError('')
              setHomeConfirmAction(null)
            }}
          >
            {t.label}
          </button>
        ))}
      </div>

      {homeActionError && (
        <p className="home-action-error" role="alert">
          {homeActionError}
        </p>
      )}

      {homeConfirmAction && (
        <div
          className="home-confirm-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="home-confirm-title"
          aria-describedby="home-confirm-desc"
        >
          <div className="home-confirm-panel">
            <h2 id="home-confirm-title">
              {homeConfirmTitle}
            </h2>
            <p id="home-confirm-desc">
              {homeConfirmDescription}
            </p>
            <div className="home-confirm-actions" role="group" aria-label={homeConfirmGroupLabel}>
              <button
                type="button"
                className="btn-ghost home-confirm-cancel"
                onClick={cancelHomeConfirm}
              >
                取消
              </button>
              <button
                type="button"
                className="btn-gold home-confirm-submit"
                onClick={confirmHomeAction}
              >
                {homeConfirmSubmitLabel}
              </button>
            </div>
          </div>
        </div>
      )}

      {tab === 'modules' && (
        <section aria-label="我的模组" className="home-library-content">
          {loadingModules ? <p className="home-loading" role="status">正在读取冒险列表…</p>
            : moduleLoadError ? <div className="home-load-error" role="alert"><p>{moduleLoadError}</p><button className="btn-ghost" onClick={retryLoad}>重新读取</button></div>
            : modules.length === 0 ? <div className="home-empty-state" role="status" aria-label="暂无模组">
              <div className="home-empty-icon" aria-hidden="true">📜</div>
              <p className="home-empty-text">还没有模组，上传一个开始冒险吧</p>
              <p>也可以用朋友的房间码，加入他们的旅程。</p>
              <button type="button" className="btn-ghost" onClick={() => navigate('/lobby', { state: { entryMode: 'join' } })}>使用房间码</button>
            </div> : <div className="home-module-grid">
              {modules.map((m, i) => <ModuleCard key={m.id} m={m} featured={i === 0}
                onArt={e => { e.stopPropagation(); setArtModule(m) }}
                onSelect={() => handleSelectModule(m)} onQuick={() => handleSelectModule(m, true)} onDelete={e => handleDeleteModule(m.id, e)} />)}
            </div>}
          {/* 上传区 */}
          <div
            onClick={openUploadPicker}
            onKeyDown={handleUploadKeyDown}
            className="panel home-upload-panel"
            role="button"
            tabIndex={0}
            aria-label="上传新模组"
          >
            <input id="file-input" type="file" accept=".pdf,.docx,.doc,.md,.markdown,.txt,.json"
              ref={fileInputRef}
              className="home-upload-input"
              onChange={handleFileUpload} />
            {uploading ? (
              <p className="home-upload-status" role="status">⏳ 上传中…</p>
            ) : (
              <>
                <div className="home-upload-icon" aria-hidden="true">✦</div>
                <p className="home-upload-title">点击上传新模组</p>
                <p className="home-upload-formats">支持 PDF · DOCX · Markdown · TXT · JSON 模组包</p>
              </>
            )}
          </div>

          {artCapabilities?.enabled && <label className="module-art-upload-option">
            <input type="checkbox" checked={generateArt} disabled={uploading} onChange={e => setGenerateArt(e.target.checked)} />
            <span>{artCapabilities.unlimited ? '上传后自动补齐全套配图' : `上传后自动配图 · 最多 ${artCapabilities.max_images} 张`}，已有美术直接复用<br />
              {artCapabilities.unlimited ? '场景、人物与怪物在后台绘制，可先开始冒险' : `今日已使用 ${artCapabilities.attempts_today}/${artCapabilities.daily_limit} 次生图请求`}</span>
          </label>}
          {uploadError && (
            <p className="home-upload-error" role="alert">
              ⚠ {uploadError}
            </p>
          )}

        </section>
      )}

      {tab === 'saves' && (
        <div>
          {loadingSessions ? <p className="home-loading" role="status">正在读取冒险存档…</p>
            : sessionLoadError ? <div className="home-load-error" role="alert"><p>{sessionLoadError}</p><button className="btn-ghost" onClick={retryLoad}>重新读取</button></div>
            : sessions.length === 0 ? (
            <div className="home-empty-state" role="status" aria-label="暂无存档">
              <div className="home-empty-icon" aria-hidden="true">❦</div>
              <p className="home-empty-text">
                还没有存档，选择一个模组开始冒险吧
              </p>
              <button type="button" className="btn-ghost" onClick={openLibrary}>浏览我的模组</button>
            </div>
          ) : (
            <div className="home-save-grid">
              {sessions.map(s => (
                <article key={s.id} className="panel home-save-card">
                  <Portrait cls={classKey(s.player_class)} size="sm" />
                  <button type="button" className="home-save-body" onClick={() => resumeSession(s)} aria-label={`继续${s.save_name || s.module_name}`}>
                    <div className="home-save-title">
                      {s.save_name}
                    </div>
                    <div className="home-save-subtitle">
                      {s.player_name ? `${s.player_name} · ${s.player_race} ${s.player_class}` : s.module_name}
                    </div>
                    <div className="home-save-meta">
                      {s.is_multiplayer && (
                        <span className="home-save-room">
                          房间 {s.room_code || ''}
                        </span>
                      )}
                      <span className={`home-save-status ${s.combat_active ? 'combat' : 'explore'}`}>
                        {s.combat_active ? '⚔ 战斗中' : '🗺 探索中'}
                      </span>
                      <span className="home-save-date">
                        {s.updated_at ? new Date(s.updated_at).toLocaleString() : ''}
                      </span>
                    </div>
                  </button>
                  <button
                    className="home-save-action"
                    onClick={(e) => handleDeleteSession(s, e)}
                    title={s.is_multiplayer ? '返回房间' : '删除存档'}
                  >{s.is_multiplayer ? '↩' : '🗑'}</button>
                </article>
              ))}
            </div>
          )}
        </div>
      )}

      <footer className="home-tools">
        <div className="home-tools-heading"><span>行前准备</span><p>认识你的英雄，也熟悉这张冒险桌。</p></div>
        <div className="home-tools-links">
          <button type="button" className="btn-ghost" onClick={() => navigate('/gallery')}>❖ 职业图鉴 <span aria-hidden="true">↗</span></button>
          <button type="button" className="btn-ghost" onClick={() => navigate('/scene-art')}>▧ 场景与人物素材 <span aria-hidden="true">↗</span></button>
        </div>
        {tutorialProgress < 4 ? <div className="home-tutorial-slot"><TutorialEntryCard progress={tutorialProgress} total={4} onOpen={() => setTutorialOpen(true)} /></div>
          : <div className="home-tutorial-complete"><span>✓ 已完成启蒙圣所</span><button className="btn-ghost home-tutorial-replay" onClick={() => setTutorialOpen(true)}>重温教程</button></div>}
      </footer>

      {artModule && <ModuleArtStudio key={artModule.id} module={artModule} capabilities={artCapabilities} onClose={() => setArtModule(null)} />}
      {/* 教程顶层容器 —— welcome → runner */}
      <TutorialHost
        open={tutorialOpen}
        onClose={() => {
          setTutorialOpen(false)
          try { localStorage.setItem('tutorial_seen', '1') } catch (e) {}
        }}
      />
    </main>
  )
}

/* ── 模组卡 ── */
function ModuleCard({ m, featured, onSelect, onQuick, onDelete, onArt }) {
  const ready = m.parse_status === 'done'
  const cover = /矿|洞|地下|mine|cave/i.test(m.name) ? 'cave' : /港|灯|海|harbor|beacon/i.test(m.name) ? 'harbor' : 'camp'
  return (
    <article
      className={`panel-ornate home-module-card ${featured && ready ? 'is-featured' : ''}`}
      data-ready={ready ? 'true' : 'false'}
    >
      <div className="home-module-cover"><img src={`/assets/scene-library-v2/${cover}-v1-640.webp`} alt="" loading="lazy" /><span>氛围插画</span></div>
      {featured && ready && (
        <div className="home-module-featured">
          <span className="tag tag-gold home-module-featured-tag">✦ 最近加入</span>
        </div>
      )}
      <div className="home-module-body">
        <h3 className="display-title home-module-title">{m.name}</h3>
        <p className="home-module-setting">{ready ? '先准备你的角色，再走进故事。' : '模组准备就绪后，即可开始冒险。'}</p>
      </div>
      <div className="home-module-meta">
        <StatusBadge status={m.parse_status} />
        {ready && m.level_min != null && (
          <span className="tag tag-info home-module-tag">{m.level_min}–{m.level_max} 级</span>
        )}
        {ready && m.recommended_party_size != null && (
          <span className="tag tag-blue home-module-tag">建议 {m.recommended_party_size} 人队伍</span>
        )}
      </div>
      {ready && (
        <div className="home-card-actions">
          <button className="btn-gold" type="button" onClick={onSelect} aria-label={`开始冒险：${m.name}`}>开始冒险 <span aria-hidden="true">→</span></button>
          <button type="button" className="btn-ghost" onClick={onQuick} title="酒馆铜镜 · 一句话生成英雄">✦ 60 秒极速建卡</button>
          {onArt && <button className="btn-ghost" type="button" onClick={onArt}>美术资产</button>}
        </div>
      )}
      <button type="button" className="btn-ghost home-module-delete" onClick={onDelete} aria-label={`删除模组：${m.name}`}>删除</button>
    </article>
  )
}

/* ── 状态徽章 ── */
function StatusBadge({ status }) {
  const map = {
    pending:    { text: '等待解析', cls: 'tag-info' },
    processing: { text: '解析中…', cls: 'tag-magic' },
    done:       { text: '✓ 已就绪', cls: 'tag-ok' },
    failed:     { text: '✗ 失败', cls: 'tag-danger' },
  }
  const s = map[status] || map.pending
  return (
    <span
      className={`tag ${s.cls} home-status-badge`}
      data-processing={status === 'processing' ? 'true' : 'false'}
    >
      {s.text}
    </span>
  )
}
