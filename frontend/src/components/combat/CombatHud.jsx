import '../../styles/combat-experience.css'
import CombatHudPortrait from './CombatHudPortrait'
import CombatHudSkillBar from './CombatHudSkillBar'
import CombatHudCombatLog from './CombatHudCombatLog'
import CombatHudSlots from './CombatHudSlots'
import CombatHudControls from './CombatHudControls'
import CombatQuickInventory from './CombatQuickInventory'
import CombatDeathSavePanel from './CombatDeathSavePanel'
import CombatHudIntentSummary from './CombatHudIntentSummary'

export default function CombatHud({
  session,
  combat,
  onRefresh,
  playerClass,
  playerSubclass,
  playerLevel,
  turnState,
  skillBar,
  selectedTarget,
  entities,
  tokenLabels = {},
  prediction,
  logs,
  logsEndRef,
  logFloatingOpen = true,
  playerSpellSlots,
  controlledCharacter,
  isProcessing,
  isPlayerTurn,
  canDelayTurn = isPlayerTurn,
  delayTurnOptions = [],
  delayAfterEntityId = '',
  syncBlocked = false,
  moveMode,
  helpMode,
  isRanged,
  selectedWeaponName,
  tacticalShortcuts,
  classResources = {},
  useLuckyAttack = false,
  useBardicAttack = false,
  useBardicDeathSave = false,
  useBardicEndSave = false,
  onSessionChange,
  onTurnStateChange,
  onError,
  onSkillClick,
  onDeathSave,
  onEndTurn,
  onDelayTurn,
  onDelayAfterEntityChange,
  onEndConcentration,
  onToggleMove,
  onToggleRanged,
  onSelectedWeaponChange,
  onToggleLuckyAttack,
  onToggleBardicAttack,
  onToggleBardicDeathSave,
  onToggleBardicEndSave,
  onOpenManeuver,
  onOpenCharacter,
  onReturnAdventure,
  onForceEndCombat,
}) {
  return (
    <div className="combat-hud" id="combat-command-hud" role="region" aria-label="Combat command HUD">
      <a className="token-skip-link" href="#combat-battlefield">返回战场 ↑</a>
      <div className="combat-hud-left">
        <CombatHudPortrait
          tokenLabel={tokenLabels[controlledCharacter?.id || session?.player?.id]}
          selectedWeaponName={selectedWeaponName}
          session={session}
          character={controlledCharacter}
          playerClass={playerClass}
          playerSubclass={playerSubclass}
          playerLevel={playerLevel}
          turnState={turnState}
        />
      </div>

      <div className="combat-hud-center">
        <CombatHudIntentSummary
          compact
          character={controlledCharacter || session?.player}
          turnState={turnState}
          skillBar={skillBar}
          selectedTarget={selectedTarget}
          entities={entities}
          prediction={prediction}
          isPlayerTurn={isPlayerTurn}
          isProcessing={isProcessing}
          syncBlocked={syncBlocked}
          moveMode={moveMode}
          helpMode={helpMode}
          isRanged={isRanged}
          selectedWeaponName={selectedWeaponName}
          tacticalShortcuts={tacticalShortcuts}
        />

        <CombatHudSkillBar
          character={controlledCharacter}
          combat={combat}
          key={`${controlledCharacter?.id || session?.player?.id}:${combat?.round_number}:${combat?.current_turn_index}`}
          skillBar={skillBar}
          session={session}
          entities={entities}
          selectedTarget={selectedTarget}
          prediction={prediction}
          turnState={turnState}
          onSkillClick={onSkillClick}
          isPlayerTurn={isPlayerTurn}
          isProcessing={isProcessing}
          syncBlocked={syncBlocked}
        />

        <CombatHudCombatLog logs={logs} logsEndRef={logsEndRef} floatingOpen={logFloatingOpen} />
      </div>

      <div className="combat-hud-right">
        <CombatHudSlots
          session={session}
          playerSpellSlots={playerSpellSlots}
          character={controlledCharacter}
          disabled={isProcessing || syncBlocked}
          onEndConcentration={onEndConcentration}
        />
        <CombatDeathSavePanel
          turnState={turnState}
          character={controlledCharacter || session?.player}
          isPlayerTurn={isPlayerTurn}
          isProcessing={isProcessing}
          syncBlocked={syncBlocked}
          classResources={classResources}
          useBardicDeathSave={useBardicDeathSave}
          onToggleBardicDeathSave={onToggleBardicDeathSave}
          onDeathSave={onDeathSave}
        />
        <CombatQuickInventory
          combat={combat}
          controlledCharacter={controlledCharacter}
          onRefresh={onRefresh}
          session={session}
          turnState={turnState}
          isPlayerTurn={isPlayerTurn}
          disabled={isProcessing || syncBlocked}
          onSessionChange={onSessionChange}
          onTurnStateChange={onTurnStateChange}
          onError={onError}
        />
        <CombatHudControls
          key={`${controlledCharacter?.id || session?.player?.id}:${combat?.round_number}:${combat?.current_turn_index}`}
          isProcessing={isProcessing}
          isPlayerTurn={isPlayerTurn}
          canDelayTurn={canDelayTurn}
          delayTurnOptions={delayTurnOptions}
          delayAfterEntityId={delayAfterEntityId}
          syncBlocked={syncBlocked}
          moveMode={moveMode}
          isRanged={isRanged}
          selectedWeaponName={selectedWeaponName}
          classResources={classResources}
          useLuckyAttack={useLuckyAttack}
          useBardicAttack={useBardicAttack}
          useBardicEndSave={useBardicEndSave}
          character={controlledCharacter || session?.player}
          turnState={turnState}
          onEndTurn={onEndTurn}
          onDelayTurn={onDelayTurn}
          onDelayAfterEntityChange={onDelayAfterEntityChange}
          onToggleMove={onToggleMove}
          onToggleRanged={onToggleRanged}
          onSelectedWeaponChange={onSelectedWeaponChange}
          onToggleLuckyAttack={onToggleLuckyAttack}
          onToggleBardicAttack={onToggleBardicAttack}
          onToggleBardicEndSave={onToggleBardicEndSave}
          onOpenManeuver={onOpenManeuver}
          onOpenCharacter={onOpenCharacter}
          onReturnAdventure={onReturnAdventure}
          onForceEndCombat={onForceEndCombat}
        />
      </div>
    </div>
  )
}
