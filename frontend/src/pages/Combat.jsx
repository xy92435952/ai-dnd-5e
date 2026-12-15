import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { gameApi } from '../api/client'
import { useGameStore } from '../store/gameStore'
import { useUser } from '../hooks/useUser'
import { useSessionArtwork } from '../hooks/useModuleArtwork'
import { useCombatLog } from '../hooks/useCombatLog'
import { useCombatRoom } from '../hooks/useCombatRoom'
import { useCombatTargeting } from '../hooks/useCombatTargeting'
import { useCombatNavigationActions } from '../hooks/useCombatNavigationActions'
import { useCombatPageState } from '../hooks/useCombatPageState'
import { useCombatRuntime } from '../hooks/useCombatRuntime'
import { useRevisionedSync } from '../hooks/useRevisionedSync'
import DiceRollerOverlay from '../components/DiceRollerOverlay'
import { useGameMusic } from '../audio/useGameMusic'
import MultiplayerTurnBar from '../components/combat/MultiplayerTurnBar'
import PlaytestFeedbackModal from '../components/PlaytestFeedbackModal'
import TurnBanner from '../components/combat/TurnBanner'
import InitiativeRibbon from '../components/combat/InitiativeRibbon'
import ReadyAttackControl from '../components/combat/ReadyAttackControl'
import { buildCombatTokenLabels } from '../utils/entityVisual'
import { publicBattleEnvironment } from '../utils/adventurePresentation'
import CombatStage from '../components/combat/CombatStage'
import CombatOutcomeOverlay from '../components/combat/CombatOutcomeOverlay'
import { useCombatFeedback } from '../hooks/useCombatFeedback'
import CombatHud from '../components/combat/CombatHud'
import { CombatParleyControls, CombatPropPanel, CombatTacticalShortcuts } from '../components/combat/CombatTacticalActions'
import { useCombatTacticalActions } from '../hooks/useCombatTacticalActions'
import CombatOverlays from '../components/combat/CombatOverlays'
import AiTurnRecoveryPanel from '../components/AiTurnRecoveryPanel'
import SpellConsentPanel from '../components/combat/SpellConsentPanel'
import DelayedSpellCompletion from '../components/combat/DelayedSpellCompletion'
import LongCastingPanel from '../components/LongCastingPanel'
import ExplorationNarrativeCantripPanel from '../components/ExplorationNarrativeCantripPanel'
import FeatherFallDescents from '../components/FeatherFallDescents'
import { useSpellConsentCommand } from '../hooks/useSpellConsentCommand'
import PartyControlPanel from '../components/adventure/PartyControlPanel'
import { MANEUVERS } from '../data/combat'
import { COMBAT_GRID } from '../utils/combatPage'
import { buildCombatTacticalContext } from '../utils/combatTacticalContext'
import {
  formatThrownRecoverySummary,
  getRecoverableThrownWeapons,
  mergeThrownRecoveryResultIntoSession,
} from '../utils/thrownRecovery'
import '../styles/combat-v2.css'

export default function Combat() {
  const { sessionId } = useParams()
  const [reportOpen, setReportOpen] = useState(false)
  const feedback = useCombatFeedback(sessionId)
  const navigate = useNavigate()
  const { showDice } = useGameStore()

  // ── 多人联机相关 ──
  const { userId: myUserId } = useUser()
  const page = useCombatPageState()
  const revisionSync = useRevisionedSync(sessionId)
  const { room, setRoom, refreshRoom, myCharacterId } = useCombatRoom(sessionId, myUserId, {
    enabled: page.session?.is_multiplayer === true,
    revisionSync,
  })
  const {
    error,
    playerId,
  } = page
  const targeting = useCombatTargeting()
  const {
    selectedTarget, setSelectedTarget,
    moveMode, setMoveMode,
    helpMode,
    selectedWeaponName, setSelectedWeaponName,
    isRanged, setIsRanged, nonLethal, setNonLethal,
    showThreat, setShowThreat,
    aoePreview,
    aoeHover,
    aoeLockedCenter,
  } = targeting
  const log = useCombatLog()
  const {
    logs,
    logsEndRef,
    addLog,
  } = log
  const runtime = useCombatRuntime({
    sessionId,
    room,
    setRoom,
    refreshRoom,
    myUserId,
    myCharacterId,
    showDice,
    page,
    targeting,
    log,
    navigate,
    revisionSync,
  })
  const {
    session,
    setSession,
    playerClass,
    playerSubclass,
    playerLevel,
    turnState,
    combat,
    combatOver,
    isProcessing,
    spellModalOpen,
    spellQuickPick,
    playerSpellSlots,
    playerCantrips,
    smitePrompt,
    maneuverModalOpen,
    playerSubclassEffects,
    classResources,
    useLuckyAttack,
    setUseLuckyAttack,
    useBardicAttack,
    setUseBardicAttack,
    useBardicDeathSave,
    setUseBardicDeathSave,
    useBardicEndSave,
    setUseBardicEndSave,
    useBardicSpellSave,
    setUseBardicSpellSave,
    reactionPrompt,
    cuttingWordsConfirm,
    legendaryActionPrompt,
    lairActionPrompt,
    prediction,
    derived,
    wsConnected,
    wsStatus,
    combatSyncBlocked,
    combatSyncBlockedReason,
    canDriveAiTurns,
    loadSessionSnapshot,
    actions,
    reactionRecoveryPrompt,
    reactionRetryPending,
    smiteRecoveryPrompt,
    smiteRetryPending,
  } = runtime
  const displayedReaction = reactionRecoveryPrompt || reactionPrompt
  useGameMusic(combatOver ? 'explore' : combat ? 'combat' : null)
  const {
    entityPositions,
    entities: baseEntities,
    cam,
    effectivePlayerId,
    currentTurnEntry,
    canActThisTurn,
    isMyTurnMP,
    currentTurnLabel,
    walls,
    hazards,
    objectives,
    terrainDetails,
    selectedTargetEntity: baseSelectedTargetEntity,
    controlledCharacter,
    initiativeChips,
    skillBar,
    playerAvailableSpells,
    spellIdentityIssues,
    threatCells,
    aoeCells,
  } = derived
  const artwork = useSessionArtwork(session?.session_id, session?.session_revision,
    session?.game_state?.location_graph?.current_location_id, combat?.combat_revision)
  const entities = useMemo(() => Object.fromEntries(Object.entries(baseEntities || {}).map(([id, entity]) =>
    [id, artwork?.portraits?.[id] ? { ...entity, portrait: artwork.portraits[id] } : entity])), [baseEntities, artwork])
  const selectedTargetEntity = entities[baseSelectedTargetEntity?.id] || baseSelectedTargetEntity
  const currentTurnControllerName = room && currentTurnEntry
    ? (room.members || []).find(member => member.character_id === currentTurnEntry.character_id)?.display_name
    : ''
  const currentTurnEntity = currentTurnEntry?.character_id
    ? entities?.[currentTurnEntry.character_id]
    : null
  const nextTurnChip = getNextInitiativeChip(initiativeChips)
  const nextTurnName = getInitiativeChipName(nextTurnChip)
  const nextTurnTone = nextTurnChip?.t?.is_enemy || nextTurnChip?.ent?.is_enemy ? 'enemy' : 'ally'
  const canDelayTurn = (
    !combat?.reaction_pending && (canActThisTurn
    || (canDriveAiTurns && currentTurnEntry && currentTurnEntry.is_player !== true)
    )
  )
  const delayTurnOptions = useMemo(
    () => buildDelayTurnOptions(combat, entities),
    [combat, entities],
  )
  const [delayAfterEntityId, setDelayAfterEntityId] = useState('')
  const [selectedPropId, setSelectedPropId] = useState(null)
  const interactiveProps = combat?.interactive_props || []
  const selectedProp = interactiveProps.find(prop => prop.id === selectedPropId)
  const recoveryCharacterId = effectivePlayerId || playerId
  const [isRecoveringThrownWeapons, setIsRecoveringThrownWeapons] = useState(false)
  const [lastRecoveredThrownWeapons, setLastRecoveredThrownWeapons] = useState([])
  const [thrownRecoveryError, setThrownRecoveryError] = useState('')
  const [resultLoading, setResultLoading] = useState(false)
  const [resultError, setResultError] = useState('')
  const [logFloatingOpen, setLogFloatingOpen] = useState(true)
  const [tablePopoverOpen, setTablePopoverOpen] = useState(false)
  const recoverableThrownWeapons = useMemo(
    () => getRecoverableThrownWeapons(session, recoveryCharacterId),
    [session, recoveryCharacterId],
  )
  const hasCombatSnapshot = Boolean(combat)
  const reloadEncounterResult = useCallback(async () => {
    setResultLoading(true)
    setResultError('')
    try {
      const data = await loadSessionSnapshot?.({ throwOnError: true })
      if (!data) setResultError('暂时未能读取战后记录，可以重新读取或返回冒险。')
    } catch {
      setResultError('网络暂时不可用，遭遇已经结束，请重新读取战后记录。')
    } finally {
      setResultLoading(false)
    }
  }, [loadSessionSnapshot])

  useEffect(() => {
    if (!delayAfterEntityId) return
    if (!delayTurnOptions.some(option => option.value === delayAfterEntityId)) {
      setDelayAfterEntityId('')
    }
  }, [delayAfterEntityId, delayTurnOptions])

  useEffect(() => {
    if (!combatOver) {
      setLastRecoveredThrownWeapons([])
      setThrownRecoveryError('')
      return undefined
    }
    void reloadEncounterResult()
    return undefined
  }, [combatOver, hasCombatSnapshot, reloadEncounterResult])

  const handleRecoverThrownWeapons = useCallback(async () => {
    if (!recoveryCharacterId || isRecoveringThrownWeapons) return
    if (combatSyncBlocked) {
      page.setError(combatSyncBlockedReason)
      return
    }
    setIsRecoveringThrownWeapons(true)
    setThrownRecoveryError('')
    try {
      const result = await gameApi.recoverThrownWeapons(sessionId, recoveryCharacterId)
      setSession(prev => mergeThrownRecoveryResultIntoSession(prev, result))
      await loadSessionSnapshot?.({ throwOnError: true })
      const recovered = result?.recovered || []
      setLastRecoveredThrownWeapons(recovered)
      const summary = formatThrownRecoverySummary(recovered)
      if (summary) {
        addLog({
          role: 'system',
          content: `回收投掷武器：${summary}`,
          log_type: 'system',
          dice_result: result,
        })
      }
    } catch (e) {
      setThrownRecoveryError(e.message || '回收失败')
    } finally {
      setIsRecoveringThrownWeapons(false)
    }
  }, [
    addLog,
    combatSyncBlocked,
    combatSyncBlockedReason,
    isRecoveringThrownWeapons,
    loadSessionSnapshot,
    page,
    recoveryCharacterId,
    sessionId,
    setSession,
  ])

  const {
    onSkillClick,
    handleMoveTo,
    handleHelpTarget,
    handleInspectTarget,
    handleSpellHover,
    confirmCuttingWordsCheck,
    cancelCuttingWordsCheck,
    handleEndTurn,
    handleDelayTurn,
    handleEndConcentration,
    handleCastSpell,
    handleDeathSave,
    handleSmite,
    handleCancelSmite,
    handleReaction,
    handleCancelReaction,
    handleLegendaryAction,
    handleSkipLegendaryAction,
    handleLairAction,
    handleSkipLairAction,
    handleManeuver,
    setAoeHover,
    setAoeLockedCenter,
    setSpellModalOpen,
    setSpellQuickPick,
    setManeuverModalOpen,
    clearAoePreview,
  } = actions

  const {
    returnToAdventure,
    endCombatAndReturn,
    endNeedsRecovery,
    endWaitingPlacement,
    forceEndCombat,
    forceEndConfirmOpen,
    cancelForceEndCombat,
    confirmForceEndCombat,
  } = useCombatNavigationActions({
    sessionId,
    combatId: combat?.combat_id,
    loadCombat: runtime.reloadCombat,
    setError: page.setError,
    processingRef: page.processingRef,
    setIsProcessing: page.setIsProcessing,
    navigate,
    isSyncBlocked: () => combatSyncBlocked || runtime.aiNeedsRecovery,
    onBlocked: () => page.setError(runtime.aiNeedsRecovery ? '请先确认上次AI行动。' : combatSyncBlockedReason),
  })
  const tacticalContext = buildCombatTacticalContext({ combat, session })
  const consentCommand = useSpellConsentCommand({ sessionId, combatId: combat?.combat_id,
    userId: myUserId, loadCombat: runtime.reloadCombat })
  const returnNeedsRecovery = runtime.aiNeedsRecovery || runtime.concentrationNeedsRecovery || (endNeedsRecovery && !endWaitingPlacement)
  const tokenLabels = buildCombatTokenLabels(entities)
  const [changingController, setChangingController] = useState(false)
  const party = [session?.player, ...(session?.companions || [])].filter(Boolean)
  const controllers = session?.game_state?.gameplay?.controllers
  const handleChangeControl = async (characterId, kind) => {
    if (changingController || isProcessing || combatSyncBlocked) return
    setChangingController(true)
    page.processingRef.current = true
    page.setIsProcessing(true)
    if (page.aiTimer.current) clearTimeout(page.aiTimer.current)
    page.aiTimer.current = null
    page.setError('')
    try {
      await gameApi.setCharacterController(sessionId, characterId, kind)
      if (room) await refreshRoom({ preserveOnError: true, throwOnError: true })
    } catch (e) { page.setError(e.message) }
    finally {
      page.processingRef.current = false
      page.setIsProcessing(false)
      try { await runtime.reloadCombat({ throwOnError: true }) }
      catch (e) { page.setError(e.message) }
      setChangingController(false)
    }
  }

  // v0.10 — 伤害飘字（保留 floats 占位，目前未使用）
  const floats = []
  const [reconnecting, setReconnecting] = useState(false)
  const reconnectCombat = async () => {
    if (reconnecting) return
    setReconnecting(true)
    try { await runtime.reloadCombat({ scheduleAi: false }) }
    finally { setReconnecting(false) }
  }

  const tactical = useCombatTacticalActions({
    combat, sessionId, actorId: recoveryCharacterId, processingRef: page.processingRef,
    setError: page.setError, setIsProcessing: page.setIsProcessing, showDice, addLog,
    reloadCombat: runtime.reloadCombat, setCombatOver: page.setCombatOver, setSession,
  })
  const canUseTactical = canActThisTurn && !combatSyncBlocked && !combatOver && !combat?.reaction_pending
    && !runtime.attackNeedsRecovery && !runtime.spellNeedsRecovery && !runtime.maneuverNeedsRecovery && !returnNeedsRecovery
    && ((!turnState?.action_used && !turnState?.attacks_made) || turnState?.additional_actions_remaining > 0)
  const selectTacticalProp = id => { setSelectedPropId(id); setMoveMode(false) }
  const readyDisabled = !canActThisTurn || isProcessing || combatSyncBlocked || Boolean(combatOver)
    || runtime.checkNeedsRecovery || returnNeedsRecovery || runtime.attackNeedsRecovery
    || runtime.spellNeedsRecovery || runtime.maneuverNeedsRecovery || turnState?.action_used || turnState?.reaction_used
  const chooseReadyMove = targetId => actions.onSkillClick({
    k: 'ready_move', mode: 'ready_move', ready_action_type: 'move', available: true, targetId,
  })
  const knownManeuvers = classResources?.maneuvers_known ?? classResources?.maneuvers ?? playerSubclassEffects?.maneuvers ?? []
  const maneuverChoices = MANEUVERS.filter(maneuver => !maneuver.triggerOnly && !maneuver.attackManeuver
    && knownManeuvers.includes(maneuver.id)).map(maneuver => maneuver.id)
  const hasManeuverChoice = classResources?.superiority_dice_remaining > 0 && maneuverChoices.length > 0

  // ── 渲染 ───────────────────────────────────────────────
  const aiRecoveryPanel = <AiTurnRecoveryPanel key={`ai:${sessionId}:${myUserId}`}
    sessionId={sessionId} userId={myUserId} disabled={isProcessing || combatSyncBlocked}
    refresh={() => runtime.reloadCombat({ throwOnError: true, scheduleAi: false, fresh: true })}
    onRecovered={answer => { if (answer.snapshot?.combat) void runtime.reloadCombat() }} />
  const showOutcome = ['objective_success', 'objective_failed'].includes(combatOver)
    || (!combat && ['victory', 'defeat'].includes(combatOver)
      && !returnNeedsRecovery && !runtime.turnNeedsRecovery && !runtime.checkNeedsRecovery
      && !runtime.maneuverNeedsRecovery && !runtime.attackNeedsRecovery && !runtime.spellNeedsRecovery)
  if (showOutcome) return (
      <div className="combat-page-shell encounter-result-page">
        {aiRecoveryPanel}
        {runtime.maneuverNeedsRecovery && <button type="button" className="btn-primary"
          disabled={isProcessing || combatSyncBlocked} onClick={() => actions.handleManeuver()}>确认战技结果</button>}
        <CombatOutcomeOverlay sessionId={sessionId} combatOver={combatOver} encounterResult={session?.game_state?.last_encounter_result}
          resultLoading={resultLoading} resultError={resultError} onRetryResult={reloadEncounterResult}
          recoverableThrownWeapons={recoverableThrownWeapons} recoveredThrownWeapons={lastRecoveredThrownWeapons}
          isRecoveringThrownWeapons={isRecoveringThrownWeapons} recoveryError={thrownRecoveryError}
          onRecoverThrownWeapons={handleRecoverThrownWeapons}
          onReturn={() => navigate(`/adventure/${sessionId}`)} />
      </div>
    )
  if (!combat) {
    return (
      <div className="combat-loading-shell">
        {aiRecoveryPanel}
        {error
          ? <p className="combat-loading-error" role="status">{error}</p>
          : <p className="combat-loading-text" role="status">{combatOver
            ? returnNeedsRecovery ? '战斗已结束，请确认上次操作结果后继续冒险。' : '战斗已结束，进度已经保存。'
            : '加载战斗...'}</p>}
        {combatOver && <button type="button" className="btn-gold combat-recovery-return" disabled={Boolean(returnNeedsRecovery)}
          onClick={() => navigate(`/adventure/${sessionId}`)}>返回冒险</button>}
        {error && <>
          <p className="combat-loading-hint">恢复连接后会读取服务器保存的进度。</p>
          <button type="button" className="btn-primary" disabled={reconnecting}
            onClick={reconnectCombat}>{reconnecting ? '正在连接…' : '重新连接'}</button>
        </>}
        {runtime.concentrationNeedsRecovery && <button type="button" className="btn-primary"
          disabled={isProcessing || combatSyncBlocked} onClick={handleEndConcentration}>确认结束专注结果</button>}
        {endNeedsRecovery && <button type="button" className="btn-primary"
          disabled={isProcessing || combatSyncBlocked} onClick={endCombatAndReturn}>确认结束战斗结果</button>}
        {runtime.turnNeedsRecovery && <button type="button" className="btn-primary"
          disabled={isProcessing || combatSyncBlocked} onClick={actions.handleRecoverTurn}>
          确认回合结果
        </button>}
        {runtime.checkNeedsRecovery && <button type="button" className="btn-primary"
          disabled={isProcessing || combatSyncBlocked} onClick={actions.handleRecoverCheck}>
          取回行动结果
        </button>}
        {runtime.maneuverNeedsRecovery && <button type="button" className="btn-primary"
          disabled={isProcessing || combatSyncBlocked} onClick={() => actions.handleManeuver()}>确认战技结果</button>}
      </div>
    )
  }

  return (
    <div className="combat-page-shell combat-v2-shell">
      {reportOpen && <PlaytestFeedbackModal sessionId={sessionId} surface="combat"
        activeActorId={currentTurnEntry?.character_id} revision={combat.combat_revision}
        onClose={() => setReportOpen(false)} />}
      {aiRecoveryPanel}
      <DiceRollerOverlay />
      <div className="combat-v2-utility-cluster" role="group" aria-label="桌面浮岛快捷开关">
        <button type="button" className="combat-v2-pill report-trigger" onClick={() => setReportOpen(true)}>⚑ 反馈</button>
        <button
          type="button"
          className={`combat-v2-pill${logFloatingOpen ? ' active' : ''}`}
          aria-pressed={logFloatingOpen}
          onClick={() => setLogFloatingOpen(v => !v)}
        >
          战报浮窗
        </button>
        <button
          type="button"
          className={`combat-v2-pill${tablePopoverOpen ? ' active' : ''}`}
          aria-expanded={tablePopoverOpen}
          onClick={() => setTablePopoverOpen(v => !v)}
        >
          桌台与战术
        </button>
      </div>
      {combat.reaction_pending && !reactionPrompt && !reactionRecoveryPrompt && <aside className="reaction-watch" role="status">
        正在等待角色完成反应选择，完成后继续当前回合。
      </aside>}
      <div className="combat-v2-table-popover" data-open={tablePopoverOpen ? 'true' : 'false'}>
        {controllers && <PartyControlPanel
          party={party}
          controllers={controllers}
          selectedId={effectivePlayerId}
          controlledIds={session.controlled_character_ids || []}
          editableIds={session.is_multiplayer ? [session.player?.id].filter(Boolean) : party.map(character => character.id)}
          disabled={changingController || isProcessing || combatSyncBlocked}
          showActorSelect={false}
          onChangeControl={handleChangeControl}
        />}
        {!combatOver && effectivePlayerId && (session.controlled_character_ids || [effectivePlayerId]).includes(effectivePlayerId) &&
          <ExplorationNarrativeCantripPanel key={`battle-observation:${sessionId}:${myUserId}:${effectivePlayerId}`}
            sessionId={sessionId} characterId={effectivePlayerId} userId={myUserId}
            revision={combat?.session_revision ?? session.session_revision} combatRevision={combat?.combat_revision} combatMode
            disabled={isProcessing || combatSyncBlocked}
            onChanged={async () => {
              await loadSessionSnapshot()
              await runtime.reloadCombat({ throwOnError: true, scheduleAi: false })
            }} />}
        <ReadyAttackControl key={playerId || myCharacterId} actor={controlledCharacter} isRanged={isRanged}
          ready={turnState?.ready_action} combat={combat} actorId={playerId} selectedTarget={selectedTarget}
          disabled={readyDisabled} onReady={actions.handleReadyAttack} onReadyMove={chooseReadyMove} />
      </div>

      {runtime.concentrationNeedsRecovery && <div className="combat-recovery-banner" role="status">
        <span>上次结束专注尚未确认，请取回原操作结果。</span>
        <button type="button" className="btn-primary" disabled={isProcessing || combatSyncBlocked}
          onClick={handleEndConcentration}>确认结束专注结果</button>
      </div>}
      {endNeedsRecovery && <div className="combat-recovery-banner" role="status">
        <span>{endWaitingPlacement ? '有角色等待返场空格，腾出位置后继续结束战斗。' : '上次结束战斗尚未确认，请取回原操作结果。'}</span>
        <button type="button" className="btn-primary" disabled={isProcessing || combatSyncBlocked}
          onClick={endCombatAndReturn}>{endWaitingPlacement ? '继续结束战斗' : '确认结束战斗结果'}</button>
      </div>}
      {runtime.turnNeedsRecovery && <div className="combat-recovery-banner" role="status">
        <span>上次回合操作尚未确认，请重试取回结果。</span>
        <button type="button" className="btn-primary" disabled={isProcessing || combatSyncBlocked}
          onClick={actions.handleRecoverTurn}>确认回合结果</button>
      </div>}

      {runtime.checkNeedsRecovery && <div className="combat-recovery-banner" role="status">
        <span>上次移动／准备／救援／检定尚未确认，请取回原行动结果。</span>
        <button type="button" className="btn-primary" disabled={isProcessing || combatSyncBlocked}
          onClick={actions.handleRecoverCheck}>取回行动结果</button>
      </div>}

      {runtime.maneuverNeedsRecovery && <div className="combat-recovery-banner" role="status">
        <span>上次战技尚未确认，请取回原结果。</span>
        <button type="button" className="btn-primary" disabled={isProcessing || combatSyncBlocked}
          onClick={() => actions.handleManeuver()}>确认战技结果</button>
      </div>}

      {runtime.attackNeedsRecovery && !combatOver && <div className="combat-recovery-banner" role="status">
        <span>{runtime.attackWaitingForSave ? '正在等待目标完成反应或豁免选择，可以刷新进度。' : '上次攻击尚未确认完成，请继续结算。'}</span>
        <button type="button" className="btn-primary" disabled={isProcessing || combatSyncBlocked}
          onClick={actions.handleAttack}>{runtime.attackWaitingForSave ? '刷新攻击进度' : '继续结算攻击'}</button>
      </div>}

      {runtime.spellNeedsRecovery && !combatOver && <div className="combat-recovery-banner" role="status">
        <span>{runtime.spellWaiting ? '正在等待施法相关的反应或豁免选择，可以刷新进度。' : '上次法术尚未确认完成，请继续结算。'}</span>
        <button type="button" className="btn-primary" disabled={isProcessing || combatSyncBlocked}
          onClick={() => actions.handleCastSpell()}>{runtime.spellWaiting ? '刷新法术进度' : '继续结算法术'}</button>
      </div>}

      {!combatOver && !runtime.spellNeedsRecovery &&
        combat?.turn_states?.[effectivePlayerId || playerId]?.slow_spell_completions?.map(choice =>
          <DelayedSpellCompletion key={choice.pending_spell_id} choice={choice} combat={combat}
            playerId={effectivePlayerId || playerId} selectedTarget={selectedTarget}
            consentCommand={consentCommand} consentDisabled={isProcessing || combatSyncBlocked}
            disabled={!canActThisTurn || isProcessing || combatSyncBlocked || Boolean(turnState?.action_used)}
            onComplete={placement => actions.handleCastSpell(undefined, undefined, placement)} />)}

      <SpellConsentPanel combat={combat} command={consentCommand} disabled={combatSyncBlocked || combatOver} />
      {(session.controlled_character_ids || [effectivePlayerId]).includes(effectivePlayerId) &&
        <LongCastingPanel key={`${sessionId}:${myUserId}:${effectivePlayerId}`}
          sessionId={sessionId} characterId={effectivePlayerId} userId={myUserId}
          revision={`${session.session_revision}:${session.combat_revision}`}
          disabled={isProcessing || combatSyncBlocked || Boolean(combatOver)}
          onChanged={async () => {
            await loadSessionSnapshot()
            await runtime.reloadCombat({ throwOnError: true, scheduleAi: false })
          }} />}

      <MultiplayerTurnBar
        room={room}
        controller={currentTurnEntity?.controller}
        wsConnected={wsConnected}
        wsStatus={wsStatus}
        syncBlocked={combatSyncBlocked}
        currentTurnLabel={currentTurnLabel}
        isMyTurnMP={isMyTurnMP}
        controllerName={currentTurnControllerName}
        currentTurnCharacterId={currentTurnEntry?.character_id}
      />

      {combatSyncBlocked && <div className="combat-recovery-banner" role="status">
        <span>读取服务器保存的战斗进度，完成同步后再行动。</span>
        <button type="button" className="btn-primary" disabled={reconnecting}
          onClick={reconnectCombat}>{reconnecting ? '正在连接…' : '重新连接'}</button>
      </div>}

      <div className="combat-v2-top-island">
        <TurnBanner
          onFeedback={() => setReportOpen(true)}
          roundNumber={combat?.round_number || 1}
          currentTurnName={currentTurnEntry?.name}
          currentTurnEntry={currentTurnEntry}
          currentTurnEntity={currentTurnEntity}
          controlledCharacter={controlledCharacter}
          combatOver={combatOver}
          isPlayerTurn={canActThisTurn && !combatSyncBlocked && !runtime.attackNeedsRecovery && !runtime.spellNeedsRecovery && !runtime.maneuverNeedsRecovery && !returnNeedsRecovery}
          isProcessing={isProcessing}
          syncBlocked={combatSyncBlocked}
          room={room}
          controllerName={currentTurnControllerName}
          turnState={turnState}
          skillBar={skillBar}
          selectedTarget={selectedTarget}
          selectedTargetEntity={selectedTargetEntity}
          prediction={prediction}
          moveMode={moveMode}
          helpMode={helpMode}
          isRanged={isRanged}
          selectedWeaponName={selectedWeaponName}
          nextTurnName={nextTurnName}
          nextTurnTone={nextTurnTone}
          showThreat={showThreat}
          onToggleThreat={() => setShowThreat(v => !v)}
        />

        <InitiativeRibbon
          tokenLabels={tokenLabels}
          selectedTarget={selectedTarget}
          initiativeChips={initiativeChips}
          onSelectTarget={setSelectedTarget}
        />
      </div>
      <FeatherFallDescents descents={combat?.feather_fall_descents} />
      <nav className="combat-mobile-shortcuts" aria-label="战斗快捷操作">
        <button type="button" className={moveMode ? 'active' : ''}
          disabled={!canActThisTurn || isProcessing || combatSyncBlocked || !!combatOver}
          onClick={() => { actions.cancelReadyMove?.(); setMoveMode(value => !value); document.getElementById('combat-battlefield')?.scrollIntoView({block:'start'}) }}>
          {moveMode ? '退出移动' : '移动'}
        </button>
        <button type="button" disabled={readyDisabled || !selectedTarget}
          title="先选定触发目标，再选目的地；消耗本回合动作，目标移动时使用反应移动"
          onClick={() => chooseReadyMove(selectedTarget)}>
          准备移动
        </button>
        <a href="#combat-command-hud">选择行动</a>
        <a href="#combat-battlefield">查看战场</a>
      </nav>

      <CombatStage
        sessionId={sessionId}
        feedback={feedback}
        theme={combat?.grid_data?._battlefield_theme}
        environment={publicBattleEnvironment(session)}
        encounterResult={session?.game_state?.last_encounter_result}
        gridWidth={COMBAT_GRID.width}
        gridHeight={COMBAT_GRID.height}
        tokenLabels={tokenLabels}
        viewWidth={COMBAT_GRID.viewWidth}
        viewHeight={COMBAT_GRID.viewHeight}
        cam={cam}
        walls={walls}
        hazards={hazards}
        objectives={objectives}
        terrainDetails={terrainDetails}
        interactiveProps={interactiveProps}
        selectedPropId={selectedPropId}
        onSelectProp={selectTacticalProp}
        propPanel={selectedProp && <CombatPropPanel key={selectedProp.id} prop={selectedProp} props={interactiveProps}
          origin={entityPositions[recoveryCharacterId]} gridData={combat.grid_data}
          attackRanges={controlledCharacter?.derived?.prop_attack_ranges}
          isRanged={isRanged} isBusy={isProcessing} canAct={canUseTactical}
          onSelect={selectTacticalProp} onClose={() => setSelectedPropId(null)}
          onSubmit={intent => tactical.submit('prop', intent)} />}
        parleyControls={<CombatParleyControls entity={selectedTargetEntity} canAct={canUseTactical}
          isBusy={isProcessing} result={tactical.parleyResult} onSubmit={intent => tactical.submit('parley', intent)} />}
        tacticalContext={tacticalContext}
        entityPositions={entityPositions}
        entities={entities}
        selectedTarget={selectedTarget}
        selectedTargetEntity={selectedTargetEntity}
        currentTurnCharacterId={currentTurnEntry?.character_id}
        threatCells={threatCells}
        aoeCells={aoeCells}
        moveMode={moveMode}
        turnState={actions.isReadyMove ? actions.readyMoveTurnState : turnState}
        readyMove={actions.isReadyMove}
        evasiveAvailable={(classResources?.superiority_dice_remaining || 0) > 0
          && (classResources?.maneuvers_known || classResources?.maneuvers || []).includes('evasive')}
        helpMode={helpMode}
        aoePreview={aoePreview}
        aoeHover={aoeHover}
        aoeLockedCenter={aoeLockedCenter}
        playerId={effectivePlayerId || playerId}
        prediction={prediction}
        canInspectTarget={canActThisTurn && !combatSyncBlocked}
        inspectBusy={isProcessing}
        floats={floats}
        combatOver={combatOver}
        recoverableThrownWeapons={recoverableThrownWeapons}
        recoveredThrownWeapons={lastRecoveredThrownWeapons}
        isRecoveringThrownWeapons={isRecoveringThrownWeapons}
        thrownRecoveryError={thrownRecoveryError}
        onSelectTarget={id => { setSelectedPropId(null); setSelectedTarget(id) }}
        onInspectTarget={handleInspectTarget}
        onHelpTarget={handleHelpTarget}
        onMoveTo={handleMoveTo}
        onAoeHover={setAoeHover}
        onAoeLockCenter={(key) => {
          setAoeLockedCenter(key)
          setAoeHover(key)
        }}
        onReturn={endCombatAndReturn}
        onRecoverThrownWeapons={handleRecoverThrownWeapons}
      />

      <CombatHud
        tokenLabels={tokenLabels}
        combat={combat}
        onRefresh={runtime.reloadCombat}
        session={session}
        playerClass={playerClass}
        playerSubclass={playerSubclass}
        playerLevel={playerLevel}
        turnState={turnState}
        skillBar={skillBar}
        selectedTarget={selectedTarget}
        entities={entities}
        prediction={prediction}
        logs={logs}
        logsEndRef={logsEndRef}
        logFloatingOpen={logFloatingOpen}
        playerSpellSlots={playerSpellSlots}
        controlledCharacter={controlledCharacter}
        isProcessing={isProcessing}
        isPlayerTurn={canActThisTurn && !combatSyncBlocked && !runtime.attackNeedsRecovery && !runtime.spellNeedsRecovery && !runtime.maneuverNeedsRecovery && !returnNeedsRecovery}
        canDelayTurn={canDelayTurn && !combatSyncBlocked && !runtime.attackNeedsRecovery && !runtime.spellNeedsRecovery && !runtime.maneuverNeedsRecovery && !returnNeedsRecovery}
        delayTurnOptions={delayTurnOptions}
        delayAfterEntityId={delayAfterEntityId}
        syncBlocked={combatSyncBlocked}
        moveMode={moveMode}
        helpMode={helpMode}
        isRanged={isRanged}
        selectedWeaponName={selectedWeaponName}
        tacticalShortcuts={<CombatTacticalShortcuts isRanged={isRanged} nonLethal={nonLethal}
          onToggleNonLethal={() => setNonLethal(value => !value)}
          onOpenProps={interactiveProps.length ? () => selectTacticalProp(
            (selectedProp || interactiveProps.find(prop => prop.available_interactions?.length) || interactiveProps[0]).id,
          ) : null}
          onRecover={tactical.pending ? tactical.recover : null} />}
        onSessionChange={runtime.setSession}
        onTurnStateChange={page.setTurnState}
        onError={page.setError}
        onSkillClick={onSkillClick}
        onDeathSave={handleDeathSave}
        onEndTurn={handleEndTurn}
        onDelayTurn={handleDelayTurn}
        onDelayAfterEntityChange={setDelayAfterEntityId}
        onEndConcentration={handleEndConcentration}
        onToggleMove={() => setMoveMode(m => !m)}
        onToggleRanged={() => { setIsRanged(r => !r); setNonLethal(false); setSelectedWeaponName('') }}
        onSelectedWeaponChange={setSelectedWeaponName}
        classResources={classResources}
        useLuckyAttack={useLuckyAttack}
        useBardicAttack={useBardicAttack}
        useBardicDeathSave={useBardicDeathSave}
        useBardicEndSave={useBardicEndSave}
        onToggleLuckyAttack={() => setUseLuckyAttack(value => !value)}
        onToggleBardicAttack={() => setUseBardicAttack(value => !value)}
        onToggleBardicDeathSave={() => setUseBardicDeathSave(value => !value)}
        onToggleBardicEndSave={() => setUseBardicEndSave(value => !value)}
        onOpenManeuver={hasManeuverChoice ? () => setManeuverModalOpen(true) : undefined}
        onOpenCharacter={() => playerId && navigate(`/character/${playerId}?sessionId=${sessionId}`)}
        onReturnAdventure={returnToAdventure}
        onForceEndCombat={forceEndCombat}
      />

      <CombatOverlays
        sessionId={sessionId}
        consentCommand={consentCommand}
        smitePrompt={smitePrompt || smiteRecoveryPrompt}
        smiteRetryPending={smiteRetryPending}
        isProcessing={isProcessing}
        playerSpellSlots={playerSpellSlots}
        onSmite={handleSmite}
        onCancelSmite={handleCancelSmite}
        spellModalOpen={spellModalOpen}
        spellQuickPick={spellQuickPick}
        playerAvailableSpells={playerAvailableSpells}
        spellIdentityIssues={spellIdentityIssues}
        playerCantrips={playerCantrips}
        selectedTarget={selectedTarget}
        playerId={effectivePlayerId || playerId}
        combat={combat}
        aoeHover={aoeHover}
        aoeLockedCenter={aoeLockedCenter}
        onResetAoeCenter={() => {
          setAoeLockedCenter(null)
          setAoeHover(null)
        }}
        onCastSpell={handleCastSpell}
        onReadySpell={(spell, level, targetId, placement) => {
          setSpellModalOpen(false)
          setSpellQuickPick(null)
          clearAoePreview()
          return actions.handleReadySpell(spell, level, targetId, placement)
        }}
        useBardicSpellSave={useBardicSpellSave}
        onToggleBardicSpellSave={() => setUseBardicSpellSave(value => !value)}
        onCloseSpell={() => {
          setSpellModalOpen(false)
          setSpellQuickPick(null)
          setUseBardicSpellSave(false)
          clearAoePreview()
        }}
        onSpellHover={handleSpellHover}
        maneuverModalOpen={maneuverModalOpen}
        maneuverChoices={maneuverChoices}
        playerSubclassEffects={playerSubclassEffects}
        classResources={classResources}
        onUseManeuver={handleManeuver}
        onCloseManeuver={() => setManeuverModalOpen(false)}
        reactionPrompt={returnNeedsRecovery || runtime.turnNeedsRecovery || runtime.checkNeedsRecovery ? null : displayedReaction}
        reactionRetryPending={reactionRetryPending}
        reactionSyncMessage={combatSyncBlocked ? combatSyncBlockedReason : ''}
        cuttingWordsConfirm={cuttingWordsConfirm}
        lairActionPrompt={runtime.turnNeedsRecovery ? null : lairActionPrompt}
        legendaryActionPrompt={runtime.turnNeedsRecovery ? null : legendaryActionPrompt}
        currentCharacterId={effectivePlayerId || playerId}
        onReact={handleReaction}
        onCancelReaction={handleCancelReaction}
        onConfirmCuttingWordsCheck={confirmCuttingWordsCheck}
        onCancelCuttingWordsCheck={cancelCuttingWordsCheck}
        onUseLairAction={handleLairAction}
        onSkipLairAction={handleSkipLairAction}
        onUseLegendaryAction={handleLegendaryAction}
        onSkipLegendaryAction={handleSkipLegendaryAction}
        forceEndConfirmOpen={forceEndConfirmOpen}
        onConfirmForceEndCombat={confirmForceEndCombat}
        onCancelForceEndCombat={cancelForceEndCombat}
        error={error}
      />
    </div>
  )
}

function getNextInitiativeChip(chips = []) {
  if (!Array.isArray(chips) || chips.length === 0) return null
  const activeIndex = chips.findIndex(chip => chip?.isCur)
  if (activeIndex < 0) return null

  for (let offset = 1; offset < chips.length; offset += 1) {
    const index = (activeIndex + offset) % chips.length
    const chip = chips[index]
    if (chip && !chip.dead) return chip
  }
  return null
}

function getInitiativeChipName(chip) {
  if (!chip) return ''
  return chip.ent?.name || chip.t?.name || ''
}

function getTurnEntryId(entry) {
  return entry?.character_id || entry?.id || ''
}

function buildDelayTurnOptions(combat, entities = {}) {
  const turnOrder = Array.isArray(combat?.turn_order) ? combat.turn_order : []
  if (!turnOrder.length) return []
  const currentIndex = Math.max(0, combat?.current_turn_index ?? 0)
  return turnOrder
    .slice(currentIndex + 1)
    .map(entry => {
      const value = getTurnEntryId(entry)
      if (!value) return null
      const label = entities?.[value]?.name || entry?.name || value
      return { value: String(value), label }
    })
    .filter(Boolean)
}
