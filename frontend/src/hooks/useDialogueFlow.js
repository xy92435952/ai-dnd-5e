/**
 * useDialogueFlow — 剧场模式对话流的状态机。
 *
 * 原位：Adventure.jsx 里 dialogueMode / dialogueQueue / dialogueIdx /
 * typingText / typingDone / typingTimerRef + 2 个 useEffect + advanceDialogue。
 *
 * 抽出后 Adventure 只需：
 *   const dialogue = useDialogueFlow({ addLog })
 *   // 有新剧场内容要播 → dialogue.enterStage(queue)
 *   // UI 点击气泡 → dialogue.advance()
 *   // 渲染时读 dialogue.dialogueMode / typingText / ... 即可
 *
 * 状态机：
 *   chat  →  enterStage(queue) → stage（打字机从 idx=0 开始）
 *   stage 中 advance() → 当前段入 log，dialogueIdx+=1 或回到 chat
 *
 * 打字机分级：
 *   ≤ 60 字：30ms / 字（正常）
 *   60-150 字：18ms / 字（加速）
 *   > 150 字：整段淡入（避免长叙述让玩家干等）
 *
 * @param {{ addLog: (role:string, content:string, logType?:string, extra?:object) => void }} deps
 */
import { useCallback, useEffect, useRef, useState } from 'react'

function reconcileStreamQueue(preview, finalQueue, narrative) {
  if (!preview.queue.length || !finalQueue.length) return finalQueue
  const finalText = narrative ?? finalQueue.filter(segment => segment.role !== 'companion').map(segment => segment.text).join('')
  const retained = preview.beats.filter((_, index) => preview.prefixes[index].length <= finalText.trim().length
    && finalText.trim().startsWith(preview.prefixes[index]))
  if (!retained.length) return finalQueue
  const prefix = preview.prefixes[retained.length - 1]
  const tail = finalText.trim().slice(prefix.length)
  const queue = [...retained.flat(), ...preview.buildQueue(tail)]
  const metadata = finalQueue.find(segment => segment.role === 'dm') || {}
  const reactions = finalQueue.flatMap(segment => segment.companionReactions || [])
  const reactionIndex = queue.findLastIndex(segment => segment.role === 'dm')
  return queue.map((segment, index) => {
    const { visibility, table_reason, table_decision } = metadata
    const enriched = segment.role === 'dm' ? { ...segment, visibility, table_reason, table_decision } : segment
    return reactions.length && index === (reactionIndex < 0 ? queue.length - 1 : reactionIndex)
      ? { ...enriched, companionReactions: reactions }
      : enriched
  })
}

export function useDialogueFlow({ addLog, recordSegments = true }) {
  const [dialogueMode, setDialogueMode] = useState('chat')   // 'chat' | 'stage'
  const [showHistory,  setShowHistory]  = useState(false)    // 对话史册视图独立开关
  const [dialogueQueue, setDialogueQueue] = useState([])     // {speaker, role, text}[]
  const [dialogueIdx, setDialogueIdx]   = useState(0)
  const [typingText,  setTypingText]    = useState('')
  const [typingDone,  setTypingDone]    = useState(true)
  const typingTimerRef = useRef(null)
  const streamRef = useRef(null)
  const [isStreaming, setIsStreaming] = useState(false)
  const [stageCue, setStageCue] = useState(null)
  const [presentation, setPresentation] = useState(0)

  // 启动剧场模式。外部构造好 queue 后调这个。
  const enterStage = useCallback((queue) => {
    if (!Array.isArray(queue) || queue.length === 0) return
    streamRef.current = null
    setStageCue(null)
    setIsStreaming(false)
    setDialogueQueue(queue)
    setDialogueIdx(0)
    setPresentation(value => value + 1)
    setDialogueMode('stage')
  }, [])

  const beginStreamCue = useCallback(cue => setStageCue(cue), [])
  const pushStreamNarrative = useCallback((narrative, buildQueue) => {
    const previous = streamRef.current
    if (typeof narrative !== 'string' || (previous && !narrative.startsWith(previous.narrative))) return
    const delta = narrative.slice(previous?.narrative.length || 0)
    const segments = buildQueue(delta)
    if (!segments.length) return
    const queue = [...(previous?.queue || []), ...segments]
    streamRef.current = {
      narrative, queue, buildQueue,
      beats: [...(previous?.beats || []), segments],
      prefixes: [...(previous?.prefixes || []), narrative.trim()],
    }
    setStageCue(null)
    setIsStreaming(true)
    setDialogueQueue(queue)
    if (!previous) {
      setDialogueIdx(0)
      setPresentation(value => value + 1)
      setDialogueMode('stage')
    }
  }, [])

  const resetStage = useCallback(() => {
    if (typingTimerRef.current) clearTimeout(typingTimerRef.current)
    setDialogueMode('chat')
    setDialogueQueue([])
    setDialogueIdx(0)
    setTypingText('')
    setTypingDone(true)
  }, [])

  const finalizeStream = useCallback((finalQueue, narrative) => {
    const preview = streamRef.current
    streamRef.current = null
    setStageCue(null)
    setIsStreaming(false)
    if (!preview) {
      enterStage(finalQueue)
      return
    }
    const queue = reconcileStreamQueue(preview, finalQueue, narrative)
    if (!queue.length) {
      resetStage()
      return
    }
    const firstChange = queue.findIndex((segment, index) => segment.text !== preview.queue[index]?.text)
    setDialogueIdx(index => Math.min(index, firstChange < 0 ? queue.length - 1 : firstChange))
    setDialogueQueue(queue)
  }, [enterStage, resetStage])

  const abortStream = useCallback(() => {
    if (streamRef.current) resetStage()
    streamRef.current = null
    setStageCue(null)
    setIsStreaming(false)
  }, [resetStage])

  const currentText = dialogueQueue[dialogueIdx]?.text

  // 打字机效果：每当 idx / queue 变化逐字显示当前段
  useEffect(() => {
    if (dialogueMode !== 'stage' || currentText == null) return
    setTypingText('')
    setTypingDone(false)
    const full = currentText
    const len = full.length

    // 极长文本：不走打字机，下一帧直接显示完整内容（靠 CSS 淡入）
    if (len > 150) {
      typingTimerRef.current = setTimeout(() => {
        setTypingText(full)
        setTypingDone(true)
      }, 60)
      return () => { if (typingTimerRef.current) clearTimeout(typingTimerRef.current) }
    }

    const interval = len > 60 ? 18 : 30
    let i = 0
    const step = () => {
      i += 1
      setTypingText(full.slice(0, i))
      if (i >= len) {
        setTypingDone(true)
        return
      }
      typingTimerRef.current = setTimeout(step, interval)
    }
    typingTimerRef.current = setTimeout(step, 60)
    return () => { if (typingTimerRef.current) clearTimeout(typingTimerRef.current) }
  }, [dialogueMode, dialogueIdx, currentText, presentation])

  // 推进：点击气泡 / 按空格 / 按回车
  const advance = useCallback(() => {
    if (dialogueMode !== 'stage') return
    // 字没打完 → 立即打完
    if (!typingDone) {
      if (typingTimerRef.current) clearTimeout(typingTimerRef.current)
      const seg = dialogueQueue[dialogueIdx]
      setTypingText(seg?.text || '')
      setTypingDone(true)
      return
    }
    // 字已打完 → 当前段入 log，推进下一段
    const seg = dialogueQueue[dialogueIdx]
    if (seg && recordSegments && !streamRef.current) {
      const extra = {}
      if (seg.visibility) extra.visibility = seg.visibility
      if (seg.table_reason) extra.table_reason = seg.table_reason
      if (seg.table_decision) extra.table_decision = seg.table_decision
      if (Object.keys(extra).length > 0) {
        addLog(seg.role, seg.text, seg.role === 'dm' ? 'narrative' : seg.role, extra)
      } else {
        addLog(seg.role, seg.text, seg.role === 'dm' ? 'narrative' : seg.role)
      }
      if (Array.isArray(seg.companionReactions)) {
        seg.companionReactions.forEach(reaction => {
          if (!reaction?.text) return
          const reactionExtra = { ...extra, speaker: reaction.speaker }
          addLog('companion', reaction.text, 'companion', reactionExtra)
        })
      }
    }
    const next = dialogueIdx + 1
    if (next >= dialogueQueue.length) {
      if (!streamRef.current) resetStage()
    } else {
      setDialogueIdx(next)
    }
  }, [dialogueMode, dialogueIdx, dialogueQueue, typingDone, addLog, recordSegments, resetStage])

  // 空格 / 回车推进
  // Only expose this shortcut when logs are already retained by the caller.
  const finishPresentation = useCallback(() => {
    if (!recordSegments && !streamRef.current) resetStage()
  }, [recordSegments, resetStage])

  useEffect(() => {
    if (dialogueMode !== 'stage') return
    const onKey = (e) => {
      if (e.target?.closest?.('input, textarea, select, button, summary, [role="button"], [contenteditable="true"], [role="dialog"]')) return
      if (e.code === 'Space' || e.code === 'Enter') {
        e.preventDefault()
        advance()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [dialogueMode, advance])

  return {
    // 状态
    dialogueMode,
    dialogueQueue,
    dialogueIdx,
    presentation,
    typingText,
    typingDone,
    showHistory,
    isStreaming,
    stageCue,
    waitingForStream: isStreaming && typingDone && dialogueIdx === dialogueQueue.length - 1,
    beginStreamCue,
    pushStreamNarrative,
    finalizeStream,
    abortStream,
    // 动作
    enterStage,
    advance,
    finishPresentation: recordSegments ? undefined : finishPresentation,
    setShowHistory,
    // 仅兜底场景使用（一般不需要）
    setDialogueMode,
  }
}
