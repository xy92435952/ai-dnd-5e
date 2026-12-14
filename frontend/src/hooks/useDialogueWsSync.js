/**
 * useDialogueWsSync — Adventure 多人 WS 事件分发器（专管"DM 流程 + 房间成员刷新"）。
 *
 * 原位：Adventure.jsx 主体 onWsEvent useCallback 大段 switch（>40 行 + 8 个 deps）。
 * 抽出后 Adventure 直接 const onWsEvent = useDialogueWsSync({...})，再把它传给
 * useWebSocket。
 *
 * 不管的事情：
 *   - WS 连接生命周期 / 心跳 / 重连（useWebSocket 自己管）
 *   - WS 重连补漏 loadSession（Adventure 自己 useEffect 监 wsConnected）
 *   - speaker 标题闪烁（Adventure 自己监 currentSpeakerUid）
 *
 * @typedef {object} Deps
 * @property {string} sessionId
 * @property {string|null} myUserId
 * @property {object|null} room
 * @property {Array<{name?: string}>} companions
 * @property {(narrative: string, companionReactions: string, companions: Array) => Array} buildDialogueQueue
 * @property {(queue: Array) => void} enterDialogueStage
 * @property {() => Promise<void>} loadSession
 * @property {(options?: object) => Promise<object|null>} [refreshRoom]
 * @property {(loading: boolean) => void} setIsLoading
 * @property {(updater: any) => void} setRoom
 * @property {(prompt: object|null) => void} setPendingExplorationReaction
 *
 * @param {Deps} deps
 * @returns {(event: import('../types/ws').WSEvent) => void}
 */
import { useCallback, useRef } from 'react'
import { roomsApi } from '../api/client'
import { mergeRealtimeRoomEvent } from './useRoomRealtime'
import { canUserSeeMultiplayerVisibility, findUserGroup } from '../utils/multiplayerTimeline'

function isVisibleToMe(event, myUserId, room) {
  return canUserSeeMultiplayerVisibility(event?.visibility, {
    myUserId,
    myUserGroup: findUserGroup(room, myUserId),
  })
}

export function useDialogueWsSync({
  sessionId,
  myUserId,
  room,
  companions,
  buildDialogueQueue,
  enterDialogueStage,
  pushStreamNarrative,
  finalizeStream,
  abortStream,
  loadSession,
  refreshRoom,
  setIsLoading,
  setRoom,
  setPendingExplorationReaction,
  onTableDice,
  setPendingCheck,
}) {
  const draft = useRef(null)
  const closedStream = useRef(null)
  const remoteThinking = useRef(null)
  return useCallback((event) => {
    switch (event.type) {
      case 'check_pending_ceremony':
      case 'dice_roll_ceremony':
      case 'dice_reaction_updated':
        onTableDice?.(event)
        if (event.type === 'check_pending_ceremony' && event.actor_user_id === myUserId && event.help_assist) {
          setPendingCheck?.(prev => prev?.check_id === event.check_id && prev.phase !== 'resolved'
            ? { ...prev, advantage: event.advantage, disadvantage: event.disadvantage, help_assist: event.help_assist }
            : prev)
        }
        break

      case 'dm_thinking_start':
        // 别的玩家提交行动 → 我方同步显示"DM 思考中"
        if (event.by_user_id && event.by_user_id !== myUserId) {
          if (event.stream_id) remoteThinking.current = event.stream_id
          setIsLoading(true)
        }
        break

      case 'dm_stream_disconnect':
        if (draft.current || remoteThinking.current) {
          draft.current = null
          remoteThinking.current = null
          abortStream?.()
          setIsLoading(false)
        }
        break

      case 'dm_stream_beat': {
        if (!event.stream_id || event.stream_id === closedStream.current || event.by_user_id === myUserId
            || !isVisibleToMe(event, myUserId, room)) break
        if (draft.current?.id === event.stream_id && event.beat_index <= draft.current.index) break
        if (draft.current && draft.current.id !== event.stream_id) abortStream?.()
        draft.current = { id: event.stream_id, index: event.beat_index }
        pushStreamNarrative?.(event.narrative_so_far, text => buildDialogueQueue(text, '', companions))
        break
      }

      case 'dm_stream_abort':
        if (event.by_user_id !== myUserId && isVisibleToMe(event, myUserId, room)) {
          closedStream.current = event.stream_id
          if (draft.current?.id === event.stream_id) {
            draft.current = null
            abortStream?.()
          }
          if (remoteThinking.current === event.stream_id) remoteThinking.current = null
          if (!draft.current && !remoteThinking.current) setIsLoading(false)
        }
        break

      case 'dm_responded': {
        if (!isVisibleToMe(event, myUserId, room)) break
        setPendingExplorationReaction?.(null)
        const isMe = event.by_user_id && event.by_user_id === myUserId
        if (!isMe) {
          // 非发言者：用广播 payload 本地启动剧场，避免变只读观众
          if (remoteThinking.current === event.stream_id) remoteThinking.current = null
          if (!remoteThinking.current) setIsLoading(false)
          const queue = buildDialogueQueue(event.narrative, event.companion_reactions, companions)
          if (event.visibility && Array.isArray(queue)) {
            queue.forEach(seg => {
              if (seg?.role === 'dm') seg.visibility = event.visibility
            })
          }
          if (event.table_reason && Array.isArray(queue)) {
            queue.forEach(seg => {
              if (seg?.role === 'dm') seg.table_reason = event.table_reason
            })
          }
          if (event.table_decision && Array.isArray(queue)) {
            queue.forEach(seg => {
              if (seg?.role === 'dm') seg.table_decision = event.table_decision
            })
          }
          if (event.stream_id && draft.current?.id === event.stream_id) {
            closedStream.current = event.stream_id
            draft.current = null
            if (finalizeStream) finalizeStream(queue, event.narrative)
            else if (queue.length) enterDialogueStage(queue)
          } else if (!draft.current) {
            if (event.stream_id) closedStream.current = event.stream_id
            if (queue.length > 0) enterDialogueStage(queue)
          }
        }
        // 发言者也需要 loadSession —— 广播里没有 player_choices / scene_vibe / clues
        // 这些是发言者侧通过 HTTP 响应单独拿的；loadSession 拉一次最新 game_state
        loadSession()
        break
      }

      case 'dm_speak_turn':
        setRoom(prev => prev ? { ...prev, _currentSpeaker: event.user_id } : prev)
        break

      case 'room_state_updated':
        setRoom(prev => mergeRealtimeRoomEvent(prev, event))
        break

      case 'gameplay_updated':
        void loadSession()
        break

      case 'exploration_reaction_prompt':
        if (event.prompt) {
          setPendingExplorationReaction?.(event.prompt)
          setIsLoading(false)
        }
        break

      case 'member_online':
      case 'member_offline':
      case 'member_joined':
      case 'character_claimed':
        if (Array.isArray(event.members)) {
          setRoom(prev => mergeRealtimeRoomEvent(prev, event))
          break
        }
        // 成员事件：拉一次最新房间信息（包含 is_online / character_id 等）
        if (refreshRoom) {
          void refreshRoom({ preserveOnError: true })
        } else {
          roomsApi.get(sessionId)
            .then(r => r?.is_multiplayer && setRoom({ ...r, _currentSpeaker: r.current_speaker_user_id }))
            .catch(() => {})
        }
        break

      case 'member_left':
      case 'host_transferred':
        setRoom(prev => mergeRealtimeRoomEvent(prev, event))
        if (refreshRoom) {
          void refreshRoom({ preserveOnError: true })
        } else {
          roomsApi.get(sessionId)
            .then(r => r?.is_multiplayer && setRoom({ ...r, _currentSpeaker: r.current_speaker_user_id }))
            .catch(() => {})
        }
        break

      default: break
    }
  }, [
    sessionId,
    myUserId,
    room,
    companions,
    buildDialogueQueue,
    enterDialogueStage,
    pushStreamNarrative,
    finalizeStream,
    abortStream,
    loadSession,
    refreshRoom,
    setIsLoading,
    setRoom,
    setPendingExplorationReaction,
    onTableDice,
    setPendingCheck,
  ])
}
