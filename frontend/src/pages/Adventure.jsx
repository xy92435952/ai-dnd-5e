import RulesPanel from '../components/RulesPanel'
import LongCastingPanel from '../components/LongCastingPanel'
import FeatherFallDescents from '../components/FeatherFallDescents'
import ExplorationApproachPanel from '../components/ExplorationApproachPanel'
import ExplorationAreaSpellPanel from '../components/ExplorationSleepPanel'
import ExplorationNarrativeCantripPanel from '../components/ExplorationNarrativeCantripPanel'
import WorldBanishmentReturnsPanel from '../components/WorldBanishmentReturnsPanel'
import AiTurnRecoveryPanel from '../components/AiTurnRecoveryPanel'
import { aiTurnCommands, subscribeAiTurn } from '../api/aiTurnCommands'
import { useGameMusic } from '../audio/useGameMusic'
/**
 * Adventure — 以处境、叙事和下一步行动为中心的冒险界面
 *
 * 布局：
 *   顶部章节条（自动存档 / 章节名 / 快捷按钮）
 *   当前处境（目标 / 地点 / 时间 / 行动角色）
 *   近期叙事与行动区（历史折叠 / 可跳过演出 / 编号选项 / 自由输入）
 *   按需展开的队伍协作工具，以及等待、恢复和休息结果反馈
 *   底部 HUD（队伍头像 + 目标与线索 + 密语/卷宗）
 *
 * 保留原有业务逻辑：
 *   - gameApi.action / skillCheck / rest / saveCheckpoint / generateJournal
 *   - charactersApi.prepareSpells
 *   - useWebSocket 多人联机事件
 *   - 3D 骰子（DiceRollerOverlay）
 *   - pendingCheck 检定流
 *   - PrepareSpellsModal / JournalModal / RestModal（保留定义）
 */
import { useEffect, useMemo, useRef, useCallback, useState, useSyncExternalStore } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { gameApi } from '../api/client'
import { useGameStore } from '../store/gameStore'
import { useWebSocket } from '../hooks/useWebSocket'
import DiceRollerOverlay from '../components/DiceRollerOverlay'
import PlaytestFeedbackModal from '../components/PlaytestFeedbackModal'
import DialogueHistoryView from '../components/DialogueHistoryView'
import { useUser } from '../hooks/useUser'
import MultiplayerDiceCeremony from '../components/adventure/MultiplayerDiceCeremony'
import { useTableDice } from '../hooks/useTableDice'
import { useSkillCheck } from '../hooks/useSkillCheck'
import { useDialogueFlow } from '../hooks/useDialogueFlow'
import { useAdventureSession } from '../hooks/useAdventureSession'
import { useAdventureActions } from '../hooks/useAdventureActions'
import { sceneActionBlockedReason } from '../utils/scenePresence'
import { useAdventureMultiplayer } from '../hooks/useAdventureMultiplayer'
import { useAdventureRoom } from '../hooks/useAdventureRoom'
import { useAdventureDerivedState, useAdventureUiState } from '../hooks/useAdventureUiState'
import { useDialogueWsSync } from '../hooks/useDialogueWsSync'
import { useRevisionedSync } from '../hooks/useRevisionedSync'
import RestModal from '../components/adventure/RestModal'
import PartyControlPanel from '../components/adventure/PartyControlPanel'
import AdventureActionRecovery from '../components/adventure/AdventureActionRecovery'
import JournalModal from '../components/adventure/JournalModal'
import SessionChronicleModal from '../components/SessionChronicleModal'
import CheckpointModal from '../components/adventure/CheckpointModal'
import LootModal from '../components/adventure/LootModal'
import ParchmentMiniMap from '../components/adventure/ParchmentMiniMap'
import LocationMapModal from '../components/adventure/LocationMapModal'
import PrepareSpellsModal from '../components/adventure/PrepareSpellsModal'
import CharacterCommandRecovery from '../components/inventory/CharacterCommandRecovery'
import MultiplayerSpeakBar from '../components/adventure/MultiplayerSpeakBar'
import AdventureTopBar from '../components/adventure/AdventureTopBar'
import AdventureSituation from '../components/adventure/AdventureSituation'
import AdventureRewards from '../components/adventure/AdventureRewards'
import AdventurePeople from '../components/adventure/AdventurePeople'
import { useSessionArtwork } from '../hooks/useModuleArtwork'
import AdventureProgress from '../components/adventure/AdventureProgress'
import AdventureRestResult from '../components/adventure/AdventureRestResult'
import AdventureRestRecovery from '../components/adventure/AdventureRestRecovery'
import '../styles/adventure-decision.css'
import '../styles/adventure-art.css'
import DialoguePanel from '../components/adventure/DialoguePanel'
import AdventureBottomHud from '../components/adventure/AdventureBottomHud'
import MultiplayerPartyPanel from '../components/adventure/MultiplayerPartyPanel'
import MultiplayerTableNotice from '../components/adventure/MultiplayerTableNotice'
import MultiplayerTimelinePanel from '../components/adventure/MultiplayerTimelinePanel'
import { buildDialogueQueue as buildDialogueQueueFromText } from '../utils/dialogue'
import { getRestoredExplorationReactionPrompt, getRestoredTurnState, prepareOpeningStage } from '../utils/adventureSessionLoaded'
import AdventureSpeakerStage from '../components/adventure/AdventureSpeakerStage'
import { setRoleVoiceEnabled } from '../audio/voiceActing'
import { useAdventureVoiceActing } from '../hooks/useAdventureVoiceActing'
import { resolveAdventureSpeakerStage } from '../utils/adventureSpeakerFocus'
import '../styles/adventure-v2.css'

const subscribeActionRecovery = callback => {
  window.addEventListener('adventure-action-change', callback)
  return () => window.removeEventListener('adventure-action-change', callback)
}

export default function Adventure() {
  const { sessionId } = useParams()
  const navigate = useNavigate()
  const { isLoading, setIsLoading } = useGameStore()

  // session / player / companions + loadSession 都在 useAdventureSession 里
  // logs 留给 Adventure 自己（因为 addLog 在太多地方被调用，state 留在这里最简单）
  // onLoaded 回调在 hook 解构后定义，通过 ref 传递（见 hook 内部）
  const {
    logs, setLogs, addLog,
    input, setInput,
    choices, setChoices,
    error, setError,
    restOpen, setRestOpen,
    prepareOpen, setPrepareOpen,
    journalOpen, setJournalOpen,
    journalText, setJournalText,
    journalLoading, setJournalLoading,
    pendingExplorationReaction, setPendingExplorationReaction,
  } = useAdventureUiState()

  // 对话流系统（v0.10.1）— 状态机 + 打字机 + 空格推进都在 useDialogueFlow 里
  // Adventure 只需要：enterStage(queue) 启动剧场；advance() 推进；读 dialogueMode/typingText 渲染

  const logsEndRef = useRef(null)
  const inputRef = useRef(null)
  const syncNoticeTimerRef = useRef(null)
  const [syncNotice, setSyncNotice] = useState('')
  const [checkpointOpen, setCheckpointOpen] = useState(false)
  const [lootOpen, setLootOpen] = useState(false)
  const [mapOpen, setMapOpen] = useState(false)
  const [journalFocus, setJournalFocus] = useState('')
  const [feedbackTarget, setFeedbackTarget] = useState(null)
  const [chronicleOpen, setChronicleOpen] = useState(false)
  const [encounterSelectingId, setEncounterSelectingId] = useState('')
  const [selectedActorId, setSelectedActorId] = useState(null)
  const [stageFocusKey, setStageFocusKey] = useState('')
  const [tableDrawerOpen, setTableDrawerOpen] = useState(false)
  const takeoverRequest = useRef(null)

  const { userId: myUserId } = useUser()
  const { ceremony, receive: onTableDice, restore: restoreTable, dismiss: dismissTable } = useTableDice(sessionId, myUserId)
  const pendingAction = useSyncExternalStore(subscribeActionRecovery,
    () => gameApi.pendingAction?.(sessionId, myUserId) || null)
  const retryableAction = useSyncExternalStore(subscribeActionRecovery,
    () => gameApi.retryableAction?.(sessionId, myUserId) || false)
  useEffect(() => {
    if (!pendingAction) {
      const failedDraft = gameApi.actionDraft?.(sessionId, myUserId)
      if (failedDraft) setInput(previous => previous || failedDraft)
    }
  }, [sessionId, myUserId, pendingAction, setInput])
  const revisionSync = useRevisionedSync(sessionId)

  // ════════════════════════════════════════════════════════
  // hooks 顺序约定（必须严格按依赖链声明，否则 useCallback / useEffect
  // 的 deps 数组会触发 TDZ ReferenceError，整页白屏）：
  //   1. addLog                        基础 log 操作
  //   2. useDialogueFlow               对话流（依赖 addLog）
  //   3. handleSessionLoaded 函数      闭包内引用下面的 hook 返回值，函数本身定义无副作用
  //   4. useAdventureSession           暴露 session / player / companions / loadSession
  //   5. useAdventureRoom              依赖 session.is_multiplayer，避免单人局误打 room 接口
  //   6. useSkillCheck                 依赖 player.id（player 来自步骤 4）
  //   7. buildDialogueQueue            依赖 splitDmNarrative / splitCompanionReactions（纯函数）
  //   8. onWsEvent + useWebSocket      依赖 companions / buildDialogueQueue / loadSession 等
  //   9. 各种 useEffect                依赖 pendingCheck / dialogue 等
  // ════════════════════════════════════════════════════════

  // 2. 剧场模式
  const {
    dialogueMode, dialogueQueue, dialogueIdx, typingText, typingDone, presentation,
    showHistory, setShowHistory,
    isStreaming, stageCue, waitingForStream,
    beginStreamCue, pushStreamNarrative, finalizeStream, abortStream,
    enterStage: enterDialogueStage,
    advance: advanceDialogue,
    finishPresentation,
  } = useDialogueFlow({ addLog, recordSegments: false })

  // 防止同一 session 在客户端反复触发"开场剧场"（loadSession 会在 mount /
  // WS 重连 / dm_responded 多次调用，没有这个 ref 每次都 enterDialogueStage 一遍）
  const openingTriggeredRef = useRef(new Set())

  // 3. handleSessionLoaded —— 函数定义不触发 body 内部 TDZ；body 中引用的 setPendingCheck /
  //    setChoices 在调用时（loadSession async 完成）必然已初始化
  const handleSessionLoaded = (data) => {
    restoreTable(data.game_state?.table_check_ceremony)
    const restored = getRestoredTurnState(data, myUserId)
    if (restored.clearTurnState) {
      setChoices([])
      setPendingCheck(null)
    } else {
      if (restored.choices) setChoices(restored.choices)
      if (restored.pendingCheck) setPendingCheck(restored.pendingCheck)
    }
    setPendingExplorationReaction(getRestoredExplorationReactionPrompt(data))

    const opening = prepareOpeningStage(data, {
      sessionId,
      dialogueQueueLength: dialogueQueue.length,
      openingTriggered: openingTriggeredRef.current,
    })
    if (opening.openingQueue) {
      openingTriggeredRef.current.add(opening.sessionKey)
      enterDialogueStage(opening.openingQueue)
    }
    setLogs(opening.displayLogs)
  }

  // 4. session 加载（onLoaded 通过 ref 转发）
  const {
    session, setSession,
    player, setPlayer,
    companions,
    loadSession,
  } = useAdventureSession({
    sessionId,
    onLoaded: handleSessionLoaded,
    onError: (e) => setError(e.message),
    revisionSync,
  })
  const shareWhisper = async logId => {
    const resource = `whisper-share:${logId}`
    const requestToken = revisionSync.beginSnapshot(resource)
    try {
      const { log, session_revision: revision } = await gameApi.shareWhisper(sessionId, logId)
      const accepted = revisionSync.acceptSnapshot({ domain: 'session', resource, revision, requestToken })
      if (accepted.accepted) {
        setLogs(previous => previous.map(entry => entry.id === log.id ? log : entry))
        setSession(previous => previous?.session_id === sessionId
          ? { ...previous, session_revision: Math.max(previous.session_revision || 0, revision) }
          : previous)
      }
      await loadSession()
    } catch (error) {
      revisionSync.cancelSnapshot(requestToken)
      setError(error.message)
    }
  }
  const partyCharacters = [player, ...(companions || [])].filter(Boolean)
  const artwork = useSessionArtwork(session?.session_id, session?.session_revision,
    session?.game_state?.location_graph?.current_location_id, session?.combat_revision)
  const illustratedPeople = (session?.game_state?.npcs || []).map(person => artwork?.portraits?.[person.id]
    ? { ...person, portrait: artwork.portraits[person.id] } : person)
  const controlledIds = session?.controlled_character_ids ?? partyCharacters.map(character => character.id)
  const actingCharacter = partyCharacters.find(character => character.id === selectedActorId && controlledIds.includes(character.id))
    || partyCharacters.find(character => controlledIds.includes(character.id))
  const controllers = session?.game_state?.gameplay?.controllers || {}
  useEffect(() => {
    setStageFocusKey('')
  }, [logs.length, dialogueIdx, dialogueMode])
  const stageFocus = useMemo(() => resolveAdventureSpeakerStage({
    dialogueMode,
    dialogueQueue,
    dialogueIdx,
    logs,
    people: illustratedPeople,
    partyCharacters,
    manualFocusKey: stageFocusKey,
    stageCue,
  }), [dialogueMode, dialogueQueue, dialogueIdx, logs, illustratedPeople, partyCharacters, stageFocusKey, stageCue])

  const { meter: voiceMeter, voiceEnabled } = useAdventureVoiceActing({
    segment: dialogueQueue[dialogueIdx],
    segmentKey: `${sessionId}:${presentation}:${dialogueIdx}`,
    visible: session?.session_id === sessionId && dialogueMode === 'stage' && !showHistory,
  })

  // 5. 多人 room 状态（只在 session 明确为多人时加载，单人 Demo 不产生 403 噪音）
  const { room, setRoom, refreshRoom } = useAdventureRoom(sessionId, {
    enabled: session?.is_multiplayer === true,
    revisionSync,
  })

  // 6. 技能检定（依赖 player.id）
  const { pendingCheck, setPendingCheck, checkRolling, rollPending } = useSkillCheck({
    sessionId,
    playerId: actingCharacter?.id,
    player: actingCharacter,
    characters: partyCharacters,
    addLog,
    onTableRoll: session?.is_multiplayer ? onTableDice : null,
    onLuckySpent: loadSession,
    onBardicInspirationSpent: loadSession,
  })

  // 7. 把 DM 响应拼成剧场队列（HTTP 响应和 WS dm_responded 都用这个）
  const buildDialogueQueue = useCallback((text, reactions, party) => (
    buildDialogueQueueFromText(text, reactions, party)
  ), [])

  // 7. WS 事件处理 —— 整段 switch 抽到 useDialogueWsSync 里
  const onWsEvent = useDialogueWsSync({
    sessionId, myUserId, room, companions,
    buildDialogueQueue, enterDialogueStage, loadSession,
    pushStreamNarrative, finalizeStream, abortStream,
    refreshRoom, setIsLoading, setRoom, setPendingExplorationReaction, onTableDice, setPendingCheck,
  })

  const onRevisionedEvent = useCallback(event => {
    if (event.type === 'dm_stream_beat' || event.type === 'dm_stream_abort'
        || (event.type === 'dm_thinking_start' && event.stream_id)) {
      onWsEvent(event)
      return
    }
    const status = revisionSync.dispatchEvent(event, {
      apply: onWsEvent,
      refresh: () => Promise.all([
        loadSession({ throwOnError: true }),
        refreshRoom({ preserveOnError: true, throwOnError: true }),
      ]),
    })
    if (event.type === 'dm_responded' && event.stream_id) {
      const discardPreview = () => onWsEvent({ ...event, type: 'dm_stream_abort' })
      if (status?.reason === 'stale_revision') discardPreview()
      else if (status?.then) void status.then(discardPreview, discardPreview)
    }
  }, [loadSession, onWsEvent, refreshRoom, revisionSync])

  const isMultiplayerSession = session?.is_multiplayer === true
  const { connected: wsConnected, status: wsStatus, send: wsSend } = useWebSocket(
    isMultiplayerSession ? sessionId : null,
    onRevisionedEvent,
  )
  useEffect(() => {
    if (!wsConnected) onWsEvent({ type: 'dm_stream_disconnect' })
  }, [onWsEvent, wsConnected])
  const sessionRevisionStatus = revisionSync.syncStatus.session
  const sessionRevisionBlocked = revisionSync.isDomainBlocked('session')
  const multiplayerSyncBlocked = isMultiplayerSession && (
    !room || !wsConnected || sessionRevisionBlocked
  )
  const aiNeedsRecovery = Boolean(useSyncExternalStore(subscribeAiTurn,
    () => aiTurnCommands.pending(sessionId, myUserId)))
  const gameplayBlocked = multiplayerSyncBlocked || Boolean(pendingAction) || aiNeedsRecovery
  const actorBlockedReason = sceneActionBlockedReason(actingCharacter)
  const actionBlockedReason = aiNeedsRecovery
    ? '请先确认上次AI行动，再继续冒险。'
    : pendingAction
    ? '请先确认上一行动的结果，再继续冒险。'
    : session?.pending_activity
    ? '队伍有未完成的耗时活动，请先继续或停止该活动。'
    : !multiplayerSyncBlocked
    ? ''
    : !room
      ? '正在加载最新房间状态，请稍候再发言。'
      : !wsConnected
      ? '房间正在重新同步，请恢复连接后再发言。'
      : sessionRevisionStatus.state === 'error'
        ? sessionRevisionStatus.message || '房间状态同步失败，请稍后重试。'
        : '正在同步最新房间状态，请稍候再发言。'
  const encounterSelectBlockedReason = !multiplayerSyncBlocked
    ? ''
    : !room
      ? '正在加载最新房间状态，请稍候再选择遭遇。'
      : !wsConnected
      ? '房间正在重新同步，请恢复连接后再选择遭遇。'
      : sessionRevisionStatus.state === 'error'
        ? sessionRevisionStatus.message || '房间状态同步失败，请稍后重试。'
        : '正在同步最新房间状态，请稍候再选择遭遇。'
  const visibleWsStatus = wsConnected && sessionRevisionBlocked
    ? {
        state: 'unavailable',
        label: sessionRevisionStatus.state === 'error' ? '同步失败' : '同步中',
        detail: actionBlockedReason,
      }
    : wsStatus
  const showReconnectSynced = useCallback(() => {
    setSyncNotice('房间状态已重新同步')
    if (syncNoticeTimerRef.current) clearTimeout(syncNoticeTimerRef.current)
    syncNoticeTimerRef.current = setTimeout(() => setSyncNotice(''), 2400)
  }, [])

  useEffect(() => {
    if (multiplayerSyncBlocked) setSyncNotice('')
  }, [multiplayerSyncBlocked])

  const {
    currentSpeakerUid,
    isMySpeakTurn,
    currentSpeakerName,
  } = useAdventureMultiplayer({
    room,
    sessionId,
    myUserId,
    wsConnected,
    session,
    loadSession,
    refreshRoom,
    setIsLoading,
    onReconnectSynced: showReconnectSynced,
  })

  useEffect(() => () => {
    if (syncNoticeTimerRef.current) clearTimeout(syncNoticeTimerRef.current)
  }, [])

  // 8. UI 副作用 effect
  // Keep the player's scroll position while new logs and room updates arrive.

  const {
    handleAction,
    handleDiceRoll,
    handleRest,
    handleRestHitDie,
    restCommandPending, restResult, dismissRestResult, retryRestCommand,
    handleGenerateJournal,
    handlePrepareSpells,
    handleCheckpoint,
    handleExplorationReaction,
    explorationReactionRetry,
  } = useAdventureActions({
    userId: myUserId,
    sessionRevision: session?.session_revision,
    sessionId,
    playerId: player?.id,
    actorId: actingCharacter?.id,
    isLoading,
    input,
    inputRef,
    companions,
    navigate,
    addLog,
    setChoices,
    setError,
    setInput,
    setIsLoading,
    setJournalLoading,
    setJournalText,
    setPendingExplorationReaction,
    setPendingCheck,
    setPlayer,
    setPrepareOpen,
    setRestOpen,
    loadSession,
    buildDialogueQueue,
    enterDialogueStage,
    beginStreamCue,
    pushStreamNarrative,
    finalizeStream,
    abortStream,
    rollPending,
    actionBlockedReason,
    actorBlockedReason,
  })

  const handleChangeControl = async (characterId, kind) => {
    if (gameplayBlocked || isLoading) return
    setError('')
    setIsLoading(true)
    try {
      await gameApi.setCharacterController(sessionId, characterId, kind)
      if (kind === 'human') setSelectedActorId(characterId)
      await loadSession()
      if (room) await refreshRoom({ preserveOnError: true })
    } catch (e) { setError(e.message) }
    finally { setIsLoading(false) }
  }

  const handleAiTakeover = async (characterId = null) => {
    if (gameplayBlocked || isLoading) { if (gameplayBlocked) setError(actionBlockedReason); return }
    if (!takeoverRequest.current || takeoverRequest.current.characterId !== characterId) {
      takeoverRequest.current = { characterId, requestId: globalThis.crypto?.randomUUID?.() || `takeover-${Date.now()}` }
    }
    setError('')
    setIsLoading(true)
    try {
      const resp = await gameApi.aiTakeover(sessionId, {
        request_id: takeoverRequest.current.requestId,
        ...(characterId ? { character_id: characterId } : {}),
      })
      if (resp.retryable) setError(resp.narrative || '代演尚未完成，请重试续接。')
      else takeoverRequest.current = null
      if (!wsConnected && resp?.narrative) {
        const queue = buildDialogueQueue(resp.narrative, resp.companion_reactions, companions)
        if (queue.length > 0) enterDialogueStage(queue)
      }
      await loadSession()
      if (room) await refreshRoom({ preserveOnError: true })
      if (resp.combat_triggered) navigate(`/combat/${sessionId}`)
    } catch (e) { setError(e.message || '无法触发 AI 代演') }
    finally { setIsLoading(false) }
  }

  const handleOpenJournal = useCallback((focus = '') => {
    setJournalFocus(focus)
    setJournalOpen(true)
    if (!focus && !journalText && !multiplayerSyncBlocked) handleGenerateJournal()
  }, [handleGenerateJournal, journalText, multiplayerSyncBlocked, setJournalOpen])

  // 打字机效果 + 空格推进 + advanceDialogue 全部抽到 useDialogueFlow

  const {
    canPrepareSpells,
    sceneVibe,
    clues,
    questLine,
    npcUpdates,
    keyDecisions,
    recentConsequences,
    companionSignals,
    locationGraph,
    allMembers,
  } = useAdventureDerivedState({ session, player, companions, logs })
  useGameMusic(session ? 'explore' : null)

  const sharedMutationBlocked = isMultiplayerSession && !isMySpeakTurn
  const travelBlockedReason = actionBlockedReason || actorBlockedReason
    || (!actingCharacter && '请先选择一名在场角色。')
    || (sharedMutationBlocked && '请等待你的发言回合。')
    || (isLoading && '正在结算行动，请稍候。')
    || (pendingCheck && '请先完成当前检定。')
    || ((pendingExplorationReaction || explorationReactionRetry) && '请先处理探索反应。')
    || (restCommandPending && '请先完成休整。')
    || (encounterSelectingId && '正在选择遭遇，请稍候。')
    || ''
  const travel = text => {
    if (!travelBlockedReason) return handleAction(text)
  }

  const handleSelectEncounterTemplate = async (templateId) => {
    if (!templateId) return
    if (gameplayBlocked) {
      setError(actionBlockedReason || encounterSelectBlockedReason)
      return
    }
    setEncounterSelectingId(templateId)
    setError('')
    try {
      const result = await gameApi.selectEncounterTemplate(sessionId, templateId)
      setSession(prev => prev ? {
        ...prev,
        game_state: {
          ...(prev.game_state || {}),
          location_graph: result?.location_graph || prev.game_state?.location_graph,
        },
      } : prev)
      addLog('system', `已选定遭遇 · ${result?.template?.name || templateId}`, 'system')
    } catch (e) {
      setError(e.message || '无法选择遭遇。')
    } finally {
      setEncounterSelectingId('')
    }
  }

  // 早期 loading 状态
  if (!session) return (
    <div className="adventure-loading-shell">
      {error ? <div className="panel-ornate adventure-loading-panel" role="alert">
        <strong>暂时无法载入冒险</strong><p>{error}</p>
        <button className="btn-fantasy" onClick={() => { setError(''); void loadSession() }}>重新载入</button>
        <button className="btn-ghost" onClick={() => navigate('/')}>返回主页</button>
      </div> : <div className="panel-ornate adventure-loading-panel" role="status" aria-live="polite">
        ✦ 召唤冒险中… ✦
      </div>}
    </div>
  )

  // 对话史册视图（全屏覆盖）
  const report = feedbackTarget && <PlaytestFeedbackModal sessionId={sessionId} surface="adventure"
    target={feedbackTarget} activeActorId={actingCharacter?.id} revision={session.session_revision}
    onClose={() => setFeedbackTarget(null)} />
  if (showHistory) {
    return (
      <div className="adventure-history-shell">
        {report}
        <DialogueHistoryView onFeedback={setFeedbackTarget}
          session={session}
          player={player}
          onBack={() => setShowHistory(false)}
        />
      </div>
    )
  }

  return (
    <main className="adventure-page" aria-label="冒险主界面">
      {report}
      <DiceRollerOverlay check={ceremony} sessionId={sessionId} myUserId={myUserId} onUpdate={onTableDice} />
      {prepareOpen && player && <PrepareSpellsModal player={player} onSave={handlePrepareSpells} onRecovered={async result => { await loadSession(); if (!result?.pending_activity) setPrepareOpen(false) }} onClose={() => setPrepareOpen(false)} />}
      {checkpointOpen && (
        <CheckpointModal
          sessionId={sessionId}
          onSave={handleCheckpoint}
          onClose={() => setCheckpointOpen(false)}
        />
      )}
      {journalOpen && (
        <JournalModal
          session={session}
          room={room}
          text={journalText}
          loading={journalLoading}
          initialSection={journalFocus}
          onGenerate={handleGenerateJournal}
          onOpenChronicle={() => setChronicleOpen(true)}
          onClose={() => {
            setJournalOpen(false)
            setJournalFocus('')
          }}
        />
      )}
      {chronicleOpen && <SessionChronicleModal key={sessionId} sessionId={sessionId} onClose={() => setChronicleOpen(false)} />}
      {lootOpen && (
        <LootModal
          sessionId={sessionId}
          sessionRevision={session.session_revision}
          player={player}
          disabled={gameplayBlocked}
          disabledReason="房间正在重新同步，请恢复连接后再分配战利品。"
          onClaimed={async (result) => {
            const name = result?.claimed?.name || 'reward'
            addLog('system', `Loot claimed: ${name}`, 'system')
            await loadSession()
          }}
          onClose={() => setLootOpen(false)}
        />
      )}
      {mapOpen && (
        <LocationMapModal
          graph={locationGraph}
          selectingTemplateId={encounterSelectingId}
          onTravel={travel}
          travelBlockedReason={travelBlockedReason}
          disabled={gameplayBlocked || sharedMutationBlocked || isLoading}
          disabledReason={encounterSelectBlockedReason || travelBlockedReason}
          onSelectEncounter={handleSelectEncounterTemplate}
          onClose={() => setMapOpen(false)}
        />
      )}
      {restOpen && (
        <RestModal
          worldState={session?.game_state?.gameplay?.world}
          myUserId={myUserId}
          party={allMembers}
          pendingRest={session?.game_state?.gameplay?.pending_rest}
          controlledIds={session?.controlled_character_ids ?? (room ? allMembers.filter(member => {
            const controller = session?.game_state?.gameplay?.controllers?.[member.id]
            if (controller?.kind === 'human') return controller.user_id === myUserId
            if (controller?.kind === 'ai') return (room.ai_driver_user_id || room.host_user_id) === myUserId
            return member.id === player?.id || (!member.is_player && (room.ai_driver_user_id || room.host_user_id) === myUserId)
          }).map(member => member.id) : undefined)}
          onRest={handleRest}
          hitDiceWindow={session?.game_state?.gameplay?.hit_dice_window}
          onSpendHitDie={handleRestHitDie}
          disabled={isLoading || gameplayBlocked || Boolean(restCommandPending)}
          onClose={() => setRestOpen(false)}
        />
      )}

      <MultiplayerSpeakBar
        room={room}
        wsConnected={wsConnected && !sessionRevisionBlocked}
        wsStatus={visibleWsStatus}
        syncNotice={syncNotice}
        myUserId={myUserId}
        player={player}
        isMySpeakTurn={isMySpeakTurn}
        currentSpeakerUid={currentSpeakerUid}
        currentSpeakerName={currentSpeakerName}
        controllers={controllers}
        onSkipTurn={() => {
          if (gameplayBlocked) {
            setError(actionBlockedReason)
            return
          }
          wsSend({ type: 'speak_done' })
        }}
        onAiTakeover={() => handleAiTakeover()}
      />

      <AdventureTopBar
        onFeedback={() => setFeedbackTarget({})}
        onOpenMap={() => setMapOpen(true)}
        session={session}
        player={player}
        isLoading={isLoading}
        canPrepareSpells={canPrepareSpells}
        syncBlocked={gameplayBlocked}
        syncBlockedReason={actionBlockedReason}
        onHome={() => navigate('/')}
        onCheckpoint={() => {
          if (gameplayBlocked) { setError(actionBlockedReason); return }
          setCheckpointOpen(true)
        }}
        onShowHistory={() => setShowHistory(true)}
        onOpenJournal={() => handleOpenJournal()}
        onOpenRest={() => {
          if (gameplayBlocked) { setError(actionBlockedReason); return }
          setRestOpen(true)
        }}
        onOpenPrepare={() => {
          if (gameplayBlocked) { setError(actionBlockedReason); return }
          setPrepareOpen(true)
        }}
        onOpenCharacter={() => navigate(`/character/${player.id}?sessionId=${sessionId}`)}
      />

      {/* ═══ 主舞台区（UI 2.0 左景立绘四重光晕 + 右侧文学长卷） ═══ */}
      <section
        className="adventure-main-stack adventure-v2-theatre"
        aria-label="冒险行动区"
        data-has-speaker={stageFocus.mode === 'speaker' ? 'true' : 'false'}
        data-speaker-tone={stageFocus.speaker?.tone || 'neutral'}
      >
        <ParchmentMiniMap graph={locationGraph} onOpen={() => setMapOpen(true)}
          onTravel={travel} blockedReason={travelBlockedReason} />
        <div className="adventure-v2-left-stage">
          <AdventureSituation session={session} quest={questLine} scene={sceneVibe} generatedArt={artwork?.scene}
            actor={actingCharacter || player} controllers={controllers} pendingCheck={pendingCheck} />
          <AdventureSpeakerStage stageFocus={stageFocus} onSelectFocus={setStageFocusKey}
            voiceMeter={stageFocusKey ? undefined : voiceMeter} />
          <AdventureBottomHud
            allMembers={allMembers}
            activeId={actingCharacter?.id}
            controllers={controllers}
            questLine={questLine}
            clues={clues}
            npcUpdates={npcUpdates}
            keyDecisions={keyDecisions}
            recentConsequences={recentConsequences}
            companionSignals={companionSignals}
            locationGraph={locationGraph}
            onOpenCharacter={(id) => navigate(`/character/${id}?sessionId=${sessionId}`)}
            onOpenJournal={handleOpenJournal}
            onOpenMap={() => setMapOpen(true)}
            onOpenLoot={() => setLootOpen(true)}
          />
        </div>

        <div className="adventure-v2-right-scroll">
          <div className="adventure-v2-scroll-topbar">
            <span className="adventure-v2-scroll-ornament">SCENE · 叙事长卷</span>
            <button
              type="button"
              className={`adventure-v2-drawer-btn${tableDrawerOpen ? ' active' : ''}`}
              aria-expanded={tableDrawerOpen}
              onClick={() => setTableDrawerOpen(v => !v)}
            >
              桌台与托管
            </button>
          </div>

          {isMultiplayerSession && ceremony && <MultiplayerDiceCeremony key={ceremony.check_id}
            check={ceremony} sessionId={sessionId} myUserId={myUserId} room={room}
            character={actingCharacter || player} actor={partyCharacters.find(c => c.id === ceremony.actor_character_id)}
            disabledReason={multiplayerSyncBlocked ? actionBlockedReason : ''} onUpdate={onTableDice} onClose={dismissTable} />}

          <div className="adventure-v2-table-drawer" data-open={tableDrawerOpen ? 'true' : 'false'}>
            <div className="adventure-rules-strip"><RulesPanel rules={session?.game_state?.gameplay?.rules} /></div>
            <PartyControlPanel
              party={partyCharacters}
              selectedId={actingCharacter?.id}
              controllers={controllers}
              controlledIds={controlledIds}
              editableIds={session?.is_multiplayer ? [player?.id].filter(Boolean) : partyCharacters.map(character => character.id)}
              disabled={isLoading || gameplayBlocked}
              pending={Boolean(pendingCheck || pendingExplorationReaction)}
              onSelect={id => { setSelectedActorId(id); setChoices([]) }}
              onChangeControl={handleChangeControl}
              onAiAction={handleAiTakeover}
            />
            <AdventurePeople people={illustratedPeople} onDraft={text => {
              setInput(previous => previous ? `${previous}\n${text}` : text)
              finishPresentation()
              requestAnimationFrame(() => { inputRef.current?.focus(); inputRef.current?.scrollIntoView({ block: 'center' }) })
            }} />
          </div>

          <FeatherFallDescents descents={session?.game_state?.feather_fall_descents} />
          <AiTurnRecoveryPanel key={`ai:${sessionId}:${myUserId}`}
            sessionId={sessionId} userId={myUserId} disabled={isLoading || multiplayerSyncBlocked}
            refresh={() => loadSession({ throwOnError: true })} />
          {actingCharacter && <WorldBanishmentReturnsPanel key={`world-return:${sessionId}:${myUserId}:${actingCharacter.id}`}
            sessionId={sessionId} characterId={actingCharacter.id} userId={myUserId}
            revision={session.session_revision} disabled={isLoading || multiplayerSyncBlocked || aiNeedsRecovery}
            onChanged={() => loadSession({ throwOnError: true })} />}
          {actingCharacter && <ExplorationApproachPanel key={`approach:${sessionId}:${myUserId}:${actingCharacter.id}`}
            sessionId={sessionId} characterId={actingCharacter.id} userId={myUserId}
            revision={session.session_revision} disabled={isLoading || multiplayerSyncBlocked || aiNeedsRecovery}
            onChanged={() => loadSession({ throwOnError: true })} />}
          {actingCharacter && ['sleep', 'color-spray'].map(spell =>
            <ExplorationAreaSpellPanel key={[spell, sessionId, myUserId, actingCharacter.id].join(':')} spell={spell}
              sessionId={sessionId} characterId={actingCharacter.id} userId={myUserId}
              revision={session.session_revision} disabled={isLoading || multiplayerSyncBlocked || aiNeedsRecovery}
              onChanged={() => loadSession({ throwOnError: true })} />)}
          {actingCharacter && <ExplorationNarrativeCantripPanel key={['narrative-cantrip', sessionId, myUserId, actingCharacter.id].join(':')}
            sessionId={sessionId} characterId={actingCharacter.id} userId={myUserId}
            revision={session.session_revision} disabled={isLoading || multiplayerSyncBlocked || aiNeedsRecovery}
            onChanged={() => loadSession({ throwOnError: true })} />}
          {actingCharacter && <LongCastingPanel key={`${sessionId}:${myUserId}:${actingCharacter.id}`}
            sessionId={sessionId} characterId={actingCharacter.id} userId={myUserId}
            revision={session.session_revision} disabled={isLoading || multiplayerSyncBlocked || aiNeedsRecovery}
            onChanged={() => loadSession({ throwOnError: true })} />}
          {session?.pending_activity && <section aria-label="进行中的活动">
            {controlledIds.includes(session.pending_activity.character_id)
              ? <CharacterCommandRecovery key={session.pending_activity.id}
                  characterId={session.pending_activity.character_id} onError={setError}
                  onRecovered={async () => { await loadSession(); await refreshRoom({ preserveOnError: true }) }} />
              : <p role="status">队伍有未完成的耗时活动，请由该角色当前的控制者继续或停止。</p>}
          </section>}

          <AdventureRewards session={session} actor={actingCharacter || player}
            onOpenLoot={() => setLootOpen(true)}
            onOpenCharacter={() => navigate(`/character/${(actingCharacter || player).id}?sessionId=${sessionId}`)} />
          {isLoading && <AdventureProgress resolved={pendingCheck?.phase === 'resolved'} hasAction={Boolean(pendingAction)} />}
          <AdventureRestRecovery pending={restCommandPending} disabled={isLoading || multiplayerSyncBlocked} onRetry={retryRestCommand} />
          <AdventureRestResult result={restResult} onClose={dismissRestResult} />

          {session?.game_state?.gameplay?.pending_rest && (
            <div className="rest-selection-status" role="status">
              <span>队伍正在确认休息，确认或取消后继续行动。</span>
              <button className="btn-fantasy" onClick={() => setRestOpen(true)}>查看休息提议</button>
            </div>
          )}
          {!isLoading && <AdventureActionRecovery
            key={`${sessionId}:${myUserId}`}
            sessionId={sessionId}
            pending={pendingAction}
            retryable={retryableAction}
            disabled={isLoading || multiplayerSyncBlocked}
            onError={setError}
            onRecovered={async result => {
              if (result?.status === 'not_committed') {
                if (!result.command?.resolution_id) setInput(previous => previous || result.command.action_text)
                setError('')
                return
              }
              await loadSession({ throwOnError: true, snapshot: result?.session })
              if (room) await refreshRoom({ preserveOnError: true })
              if (result?.status === 'rejected') setError(result.message)
              if (['completed', 'acknowledged'].includes(result?.status)) {
                setInput(previous => previous === result.command?.action_text ? '' : previous)
                setError('')
              }
            }}
          />}

          <div className="adventure-voice-tools">
            <button type="button" className="btn-ghost adventure-voice-toggle" data-voice-control
              aria-label="角色配音快捷开关" aria-pressed={voiceEnabled}
              title={voiceEnabled ? '关闭角色配音，立即停止当前语音' : '开启角色配音'}
              onClick={() => setRoleVoiceEnabled(!voiceEnabled)}>配音：{voiceEnabled ? '开' : '关'}</button>
          </div>
          <DialoguePanel
            people={illustratedPeople}
            companions={partyCharacters}
            activeSpeakerKey={stageFocus.activeKey}
            onFocusSpeaker={setStageFocusKey}
            onFeedback={setFeedbackTarget}
            onShareWhisper={isMultiplayerSession ? shareWhisper : null}
            rules={session?.game_state?.gameplay?.rules}
            dialogueMode={dialogueMode}
            dialogueQueue={dialogueQueue}
            dialogueIdx={dialogueIdx}
            typingText={typingText}
            typingDone={typingDone}
            isStreaming={isStreaming}
            stageCue={stageCue}
            waitingForStream={waitingForStream}
            onAdvanceDialogue={advanceDialogue}
            onFinishDialogue={finishPresentation}
            logs={logs}
            logsEndRef={logsEndRef}
            pendingCheck={pendingCheck && ceremony?.check_id === pendingCheck.check_id && ceremony?.help_assist
              ? { ...pendingCheck, help_assist: ceremony.help_assist, advantage: ceremony.advantage, disadvantage: ceremony.disadvantage }
              : pendingCheck}
            pendingExplorationReaction={explorationReactionRetry || pendingExplorationReaction}
            checkRolling={checkRolling}
            onDiceRoll={handleDiceRoll}
            onExplorationReaction={handleExplorationReaction}
            choices={choices}
            player={partyCharacters.find(character => character.id === pendingCheck?.character_id) || actingCharacter || player}
            setPendingCheck={setPendingCheck}
            onAction={handleAction}
            input={input}
            setInput={setInput}
            inputRef={inputRef}
            isLoading={isLoading}
            room={room}
            isMySpeakTurn={isMySpeakTurn}
            multiplayerSyncBlocked={multiplayerSyncBlocked}
            actionBlockedReason={actionBlockedReason || actorBlockedReason}
          />

          {room && <details className="adventure-table-tools">
            <summary>队伍协作与时间线 <span>分队、共同计划、近期行动</span></summary>
            <MultiplayerTableNotice
              room={room}
              myUserId={myUserId}
              currentSeg={dialogueQueue[dialogueIdx]}
              logs={logs}
            />

            <MultiplayerPartyPanel
              room={room}
              myUserId={myUserId}
              isMySpeakTurn={isMySpeakTurn}
              isLoading={isLoading}
              syncBlocked={gameplayBlocked}
              syncBlockedReason={actionBlockedReason}
              onRoomUpdated={() => {
                void refreshRoom({ preserveOnError: true })
              }}
              onError={setError}
            />

            <MultiplayerTimelinePanel
              room={room}
              logs={logs}
              myUserId={myUserId}
            />
          </details>}
        </div>
      </section>

      {error && (
        <div className="adventure-error-toast" role="alert" aria-live="assertive">
          ⚠ {error}
          <button className="btn-ghost" onClick={() => setError('')} aria-label="关闭错误提示">×</button>
        </div>
      )}
    </main>
  )
}
