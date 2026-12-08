import StageBubble from './StageBubble'
import CompanionReactionPanel from './CompanionReactionPanel'
import CharacterPortrait from '../CharacterPortrait'
import { publicSpeaker } from '../../utils/publicSpeaker'
import '../../styles/world-people.css'

export default function DialogueStagePlayer({
  dialogueQueue,
  dialogueIdx,
  typingText,
  typingDone,
  waitingForStream = false,
  onAdvanceDialogue,
  people = [],
  companions = [],
}) {
  if (!dialogueQueue[dialogueIdx]) return null
  const currentSegment = dialogueQueue[dialogueIdx]
  const speakerEntity = publicSpeaker(currentSegment, people, companions)
  const progressText = `${dialogueIdx + 1} / ${dialogueQueue.length}`
  const advanceHint = waitingForStream ? '⋯ 剧场推演中'
    : typingDone ? '▸ 点击继续（空格/回车）' : '… 打字中（点击跳过）'
  const speaker = currentSegment.speaker || (currentSegment.role === 'dm' ? 'DM' : 'NPC')

  const handleKeyDown = (event) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      onAdvanceDialogue()
    }
  }

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={onAdvanceDialogue}
      onKeyDown={handleKeyDown}
      className="dialogue-stage-player"
      aria-label={`${speaker}剧场对白，${progressText}，${waitingForStream ? '剧场推演中' : typingDone ? '点击继续' : '点击跳过打字'}`}
    >
      {speakerEntity && <div className="dialogue-speaker-portrait"><CharacterPortrait entity={speakerEntity} /></div>}
      <StageBubble seg={currentSegment} typingText={typingText} typingDone={typingDone} />
      <CompanionReactionPanel
        reactions={currentSegment.companionReactions}
        visible={typingDone}
      />
      <div className="dialogue-stage-progress" role="status" aria-live="polite">
        <span>{progressText}</span>
        <span className={typingDone ? 'ready' : ''}>
          {waitingForStream ? <span className="adventure-stream-wait">{advanceHint}</span> : advanceHint}
        </span>
      </div>
    </div>
  )
}
