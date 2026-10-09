const auditLabels = {
  character_claimed: '玩家认领了角色',
  host_transferred: '房主已转交',
  room_dissolved: '房间已结束',
  kick_vote_cast: '队伍移除投票已更新',
  member_kicked: '一名成员已离开队伍',
}

// Presentation only: original logs remain unchanged for replay and diagnostics.
export function presentAdventureLog(text, role) {
  const value = String(text || '')
  if (role === 'system' && value.startsWith('[Room Audit] ')) {
    const event = value.slice('[Room Audit] '.length).split(' ')[0]
    return `队伍记录：${auditLabels[event] || '房间成员状态已更新'}`
  }
  if (role !== 'player') return value
  const result = value.match(/^\[服务端已结算检定 [\w-]+[：:]([^\]]+)\]/)
  if (result) return `检定已确认：${result[1]}。继续叙事。`
  return value.split(/\n\n【多人分队上下文】\n/)[0]
}
