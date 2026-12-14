/**
 * DialoguePanel — Adventure 剧场气泡、日志、选项与自由输入区域。
 */
import DialogueStagePlayer from './DialogueStagePlayer'
import DialogueLogList from './DialogueLogList'
import DialogueResponseBox from './DialogueResponseBox'

export default function DialoguePanel({
  dialogueMode,
  dialogueQueue,
  dialogueIdx,
  typingText,
  typingDone,
  isStreaming = false,
  stageCue = null,
  waitingForStream = false,
  onAdvanceDialogue,
  onFinishDialogue,
  logs,
  logsEndRef,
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
  people = [],
  companions = [],
  activeSpeakerKey = '',
  onFocusSpeaker = null,
  onShareWhisper = null,
  onFeedback = null,
}) {
  // Preserve chronological entries, while keeping the current scene beside its decisions.
  const latestNarration = logs.findLastIndex(entry => entry.role === 'dm')
  const recentStart = Math.max(0, latestNarration >= 0 ? latestNarration - 1 : logs.length - 4)
  const recentLogs = logs.slice(recentStart)
  const visibleLogs = dialogueMode === 'chat' ? recentLogs : recentLogs.filter(entry => entry.role === 'whisper')
  const earlierLogs = logs.slice(0, recentStart)
  const pendingDecision = Boolean(pendingCheck || pendingExplorationReaction)
  const hideResponse = dialogueMode === 'stage' && !pendingDecision && !stageCue
  return (
    <div
      className={`adventure-dialogue-panel${hideResponse ? ' playing' : ''}`}
      role="region"
      aria-label="冒险对话面板"
    >
      <section className="adventure-narrative" aria-label="当前叙事">
      <h2 className="adventure-narrative-heading">此刻 · 冒险现场</h2>
      {(dialogueMode === 'chat' || pendingDecision) && <a className="adventure-jump-action" href="#adventure-response">{pendingDecision ? '前往待处理选择 ↓' : '前往行动 ↓'}</a>}
      {dialogueMode === 'stage' && dialogueQueue[dialogueIdx] && (<>
        <DialogueStagePlayer
          people={people}
          companions={companions}
          dialogueQueue={dialogueQueue}
          dialogueIdx={dialogueIdx}
          typingText={typingText}
          typingDone={typingDone}
          waitingForStream={waitingForStream}
          onAdvanceDialogue={onAdvanceDialogue}
        />
        {onFinishDialogue && !isStreaming && !stageCue && <button className="btn-fantasy adventure-stage-finish" onClick={onFinishDialogue}>阅读完整叙事并行动 →</button>}
      </>)}

      {(dialogueMode === 'chat' || visibleLogs.length > 0) && (
        <DialogueLogList
          logs={visibleLogs}
          logsEndRef={logsEndRef}
          people={people}
          partyCharacters={companions}
          activeSpeakerKey={activeSpeakerKey}
          onFocusSpeaker={onFocusSpeaker}
          onShareWhisper={onShareWhisper}
          onFeedback={onFeedback}
        />
      )}
      {earlierLogs.length > 0 && <details className="adventure-narrative-history">
        <summary>回看此前记录（{earlierLogs.length} 条）</summary>
        <div className="adventure-history-entries">
          <DialogueLogList
            logs={earlierLogs}
            people={people}
            partyCharacters={companions}
            activeSpeakerKey={activeSpeakerKey}
            onFocusSpeaker={onFocusSpeaker}
            onShareWhisper={onShareWhisper}
            onFeedback={onFeedback}
          />
        </div>
      </details>}
      </section>

      <div id="adventure-response" tabIndex={-1} className={`crpg-dialogue dialogue-response-shell ${hideResponse ? 'hidden' : ''}`}>
        <DialogueResponseBox
          stageCue={stageCue}
          pendingCheck={pendingCheck}
          pendingExplorationReaction={pendingExplorationReaction}
          checkRolling={checkRolling}
          onDiceRoll={onDiceRoll}
          onExplorationReaction={onExplorationReaction}
          choices={choices}
          player={player}
          rules={rules}
          setPendingCheck={setPendingCheck}
          onAction={onAction}
          input={input}
          setInput={setInput}
          inputRef={inputRef}
          isLoading={isLoading}
          room={room}
          isMySpeakTurn={isMySpeakTurn}
          multiplayerSyncBlocked={multiplayerSyncBlocked}
          actionBlockedReason={actionBlockedReason}
        />
      </div>
    </div>
  )
}
