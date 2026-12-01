// Preview public authoritative state; the endpoint still validates at commit.
export function getRestAvailability(party = [], world = {}, type = 'long') {
  const conditions = world?.rest_conditions || {}
  const clock = world?.clock || {}
  const now = Number(clock.elapsed_minutes || 0)
  const members = type !== 'long' ? [] : party.map(member => {
    const previous = clock.last_long_rest_started?.[member.id]
    const remaining = previous == null ? 0 : Math.max(0, 1440 - (now - Number(previous)))
    const reason = member.hp_current < 1 ? '开始长休时至少需要 1 点生命值'
      : remaining > 0 ? `距离下次长休收益还需 ${Math.ceil(remaining / 60)} 小时（${remaining} 分钟）` : ''
    return { id: member.id, name: member.name, reason }
  })
  const blockedReason = conditions.rest_allowed === false ? '当前环境不允许完成休息，先寻找安全地点。'
    : type === 'long' && conditions.can_sleep === false ? '当前地点无法完成睡眠，不能获得长休收益。'
      : members.length > 0 && members.every(member => member.reason) ? '队伍当前没有角色符合长休收益条件。' : ''
  const warning = type === 'long' && (conditions.food_available === false || conditions.water_available === false)
    ? '食物或饮水不足：此次长休无法降低力竭。' : ''
  return { blockedReason, members: members.filter(member => member.reason), warning }
}


export function formatRestElapsed({ elapsed_minutes: minutes, elapsed_seconds: seconds }) {
  if (Number.isInteger(seconds) && seconds % 60) return seconds + ' 秒'
  return minutes == null ? null : minutes + ' 分钟'
}
