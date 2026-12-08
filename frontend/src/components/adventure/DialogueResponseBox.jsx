import DialoguePendingCheck from './DialoguePendingCheck'
import DialogueChoices from './DialogueChoices'
import DialogueRecoveryAffordances from './DialogueRecoveryAffordances'
import DialogueFreeSpeak from './DialogueFreeSpeak'
import ExplorationReactionPrompt from './ExplorationReactionPrompt'

export default function DialogueResponseBox({
  pendingCheck,
  pendingExplorationReaction,
  checkRolling,
  onDiceRoll,
  onExplorationReaction,
  choices,
  player,
  rules,
  setPendingCheck,
  onAction,
  input,
  setInput,
  inputRef,
  isLoading,
  room,
  isMySpeakTurn,
  multiplayerSyncBlocked = false,
  actionBlockedReason = '',
  stageCue = null,
}) {
  const actionPending = isLoading || multiplayerSyncBlocked || Boolean(actionBlockedReason)
  const disabled = actionPending || (room && !isMySpeakTurn)
  const directorCue = stageCue && <p className="adventure-director-cue" role="status">
    <strong>✦ 导演场记</strong><span>{stageCue.cue_text}</span>
  </p>

  if (pendingCheck) {
    return (<>
      {directorCue}
      <DialoguePendingCheck
        pendingCheck={pendingCheck}
        checkRolling={checkRolling}
        onDiceRoll={onDiceRoll}
        disabled={actionPending}
        disabledReason={isLoading ? '地下城主正在回应' : actionBlockedReason}
        player={player}
        onToggleLucky={() => setPendingCheck(prev => prev ? { ...prev, use_lucky: !prev.use_lucky } : prev)}
        onToggleBardicInspiration={() => setPendingCheck(prev => prev ? { ...prev, use_bardic_inspiration: !prev.use_bardic_inspiration } : prev)}
      />
    </>)
  }

  if (pendingExplorationReaction) {
    return (<>
      {directorCue}
      <ExplorationReactionPrompt
        prompt={pendingExplorationReaction}
        disabled={actionPending}
        onResolve={onExplorationReaction}
      />
    </>)
  }

  return (
    <section className="dialogue-response-box" aria-label="玩家回应">
      {directorCue}
      <div className="dialogue-response-header" role="status" aria-live="polite">
        <span className="dialogue-response-caret">▼</span>
        <span>你的回应</span>
        <span className="dialogue-response-rule" />
        {choices.length > 0 && (
          <span className="dialogue-response-shortcuts">1–{Math.min(choices.length, 9)} 快捷键</span>
        )}
      </div>

      <DialogueChoices
        choices={choices}
        player={player}
        rules={rules}
        onAction={onAction}
        disabled={disabled}
      />

      <DialogueRecoveryAffordances
        input={input}
        setInput={setInput}
        inputRef={inputRef}
        onAction={onAction}
        disabled={disabled}
      />

      <DialogueFreeSpeak
        input={input}
        setInput={setInput}
        inputRef={inputRef}
        onAction={onAction}
        isLoading={isLoading}
        room={room}
        isMySpeakTurn={isMySpeakTurn}
        multiplayerSyncBlocked={multiplayerSyncBlocked}
        actionBlockedReason={actionBlockedReason}
      />
    </section>
  )
}
