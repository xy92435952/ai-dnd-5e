import SpellModal from './SpellModal'
import ManeuverModal from './ManeuverModal'
import SmitePrompt from './SmitePrompt'
import ReactionPrompt from './ReactionPrompt'
import LegendaryActionPrompt from './LegendaryActionPrompt'

function formatCuttingWordsAction(actionType) {
  switch (actionType) {
    case 'grapple':
      return 'Grapple'
    case 'shove':
      return 'Shove'
    case 'grapple_escape':
      return 'Escape grapple'
    default:
      return 'Contested check'
  }
}

export default function CombatOverlays({
  sessionId,
  smitePrompt,
  smiteRetryPending,
  isProcessing,
  playerSpellSlots,
  onSmite,
  onCancelSmite,
  spellModalOpen,
  spellQuickPick,
  playerAvailableSpells,
  spellIdentityIssues,
  playerCantrips,
  selectedTarget,
  playerId,
  combat,
  aoeHover,
  aoeLockedCenter,
  onResetAoeCenter,
  onCastSpell,
  onReadySpell,
  onCloseSpell,
  onSpellHover,
  useBardicSpellSave,
  onToggleBardicSpellSave,
  consentCommand,
  maneuverModalOpen,
  maneuverChoices,
  playerSubclassEffects,
  classResources,
  onUseManeuver,
  onCloseManeuver,
  reactionPrompt,
  reactionRetryPending,
  reactionSyncMessage,
  cuttingWordsConfirm,
  lairActionPrompt,
  legendaryActionPrompt,
  currentCharacterId,
  onReact,
  onCancelReaction,
  onConfirmCuttingWordsCheck,
  onCancelCuttingWordsCheck,
  onUseLairAction,
  onSkipLairAction,
  onUseLegendaryAction,
  onSkipLegendaryAction,
  forceEndConfirmOpen,
  onConfirmForceEndCombat,
  onCancelForceEndCombat,
  error,
}) {
  const cuttingWordsDie = cuttingWordsConfirm?.die || `d${cuttingWordsConfirm?.faces || 6}`
  const cuttingWordsTargetName = cuttingWordsConfirm?.targetName || cuttingWordsConfirm?.targetId || 'the target'
  const cuttingWordsAction = formatCuttingWordsAction(cuttingWordsConfirm?.actionType)

  return (
    <>
      <SmitePrompt
        open={!!smitePrompt?.show}
        isCrit={smitePrompt?.isCrit}
        targetIsUndeadOrFiend={smitePrompt?.targetIsUndeadOrFiend}
        retryPending={smiteRetryPending}
        busy={isProcessing}
        error={error}
        playerSpellSlots={playerSpellSlots}
        onSmite={onSmite}
        onCancel={onCancelSmite}
      />

      {spellModalOpen && (
        <SpellModal
          key={playerId}
          sessionId={sessionId}
          spells={playerAvailableSpells}
          identityIssues={spellIdentityIssues}
          cantrips={playerCantrips}
          slots={playerSpellSlots}
          quickPick={spellQuickPick}
          selectedTarget={selectedTarget}
          playerId={playerId}
          combat={combat}
          aoeHover={aoeLockedCenter || aoeHover}
          aoeLockedCenter={aoeLockedCenter}
          onCast={onCastSpell}
          onReady={onReadySpell}
          readyDisabled={isProcessing}
          onClose={onCloseSpell}
          onSpellHover={onSpellHover}
          onResetAoeCenter={onResetAoeCenter}
          useBardicSpellSave={useBardicSpellSave}
          onToggleBardicSpellSave={onToggleBardicSpellSave}
          consentCommand={consentCommand}
        />
      )}

      {maneuverModalOpen && (
        <ManeuverModal
          combat={combat}
          playerId={playerId}
          selectedTarget={selectedTarget}
          diceType={playerSubclassEffects?.superiority_die || 'd8'}
          remaining={classResources?.superiority_dice_remaining ?? 0}
          known={maneuverChoices ?? classResources?.maneuvers_known ?? classResources?.maneuvers ?? playerSubclassEffects?.maneuvers ?? []}
          onUse={onUseManeuver}
          onClose={onCloseManeuver}
        />
      )}

      <ReactionPrompt
        combat={combat}
        prompt={reactionPrompt}
        retryPending={reactionRetryPending}
        busy={isProcessing || Boolean(reactionSyncMessage)}
        syncMessage={reactionSyncMessage}
        error={error}
        currentCharacterId={currentCharacterId}
        onReact={onReact}
        onCancel={onCancelReaction}
      />

      {cuttingWordsConfirm && (
        <div
          className="combat-cutting-words-confirm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="combat-cutting-words-confirm-title"
          aria-describedby="combat-cutting-words-confirm-desc"
        >
          <div className="combat-cutting-words-confirm-panel" data-action={cuttingWordsConfirm.actionType || 'contested_check'}>
            <h2 id="combat-cutting-words-confirm-title">Use Cutting Words?</h2>
            <p id="combat-cutting-words-confirm-desc">
              Spend Bardic Inspiration to subtract {cuttingWordsDie} from {cuttingWordsTargetName}'s contested check.
            </p>
            <div className="combat-cutting-words-confirm-meta" role="group" aria-label="Cutting Words roll context">
              <span>{cuttingWordsDie}</span>
              <span>{cuttingWordsAction}</span>
              <span>{cuttingWordsTargetName}</span>
            </div>
            <div className="combat-cutting-words-confirm-actions" role="group" aria-label="Cutting Words confirmation actions">
              <button
                type="button"
                className="btn-ghost combat-cutting-words-confirm-cancel"
                onClick={onCancelCuttingWordsCheck}
              >
                Skip
              </button>
              <button
                type="button"
                className="btn-gold combat-cutting-words-confirm-submit"
                onClick={onConfirmCuttingWordsCheck}
              >
                Use Cutting Words
              </button>
            </div>
          </div>
        </div>
      )}

      <LegendaryActionPrompt
        prompt={lairActionPrompt}
        variant="lair"
        onUse={onUseLairAction}
        onSkip={onSkipLairAction}
      />

      <LegendaryActionPrompt
        prompt={lairActionPrompt ? null : legendaryActionPrompt}
        onUse={onUseLegendaryAction}
        onSkip={onSkipLegendaryAction}
      />

      {forceEndConfirmOpen && (
        <div
          className="combat-force-end-confirm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="combat-force-end-confirm-title"
          aria-describedby="combat-force-end-confirm-desc"
        >
          <div className="combat-force-end-confirm-panel">
            <h2 id="combat-force-end-confirm-title">强制结束战斗</h2>
            <p id="combat-force-end-confirm-desc">
              结束遭遇后返回冒险场景。仍在持续的放逐会继续计时；已有返场后果须先处理。
            </p>
            <div className="combat-force-end-confirm-actions" role="group" aria-label="强制结束战斗操作">
              <button
                type="button"
                className="btn-ghost combat-force-end-confirm-cancel"
                onClick={onCancelForceEndCombat}
              >
                取消
              </button>
              <button
                type="button"
                className="btn-gold combat-force-end-confirm-submit"
                onClick={onConfirmForceEndCombat}
              >
                确认结束
              </button>
            </div>
          </div>
        </div>
      )}

      {error && (
        <div className="combat-overlay-error" role="alert">
          <span aria-hidden="true">⚠</span>
          <span>{error}</span>
        </div>
      )}
    </>
  )
}
