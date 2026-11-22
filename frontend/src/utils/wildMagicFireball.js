// These public aliases describe one saved event. Do not concatenate them or
// infer a child from the surge table's description.
export function savedWildFireball(result = {}) {
  const candidates = [result?.dice_detail?.wild_magic_fireball,
    result?.wild_magic_surge?.fireball_result, result?.dice_result?.dice?.wild_magic_fireball,
    result?.dice_result?.wild_magic_fireball,
    result?.log_dice_result?.dice?.wild_magic_fireball, result?.dice?.wild_magic_fireball,
    result?.wild_magic_fireball, result?.type === 'wild_magic_surge' ? result.fireball_result : null]
  return candidates.find(child => child && typeof child === 'object' && !Array.isArray(child)) || null
}

export function wildFireballApplied(child) {
  return Boolean(child && (!child.status || child.status === 'completed'))
}

export function wildFireballReadyAlias(result) {
  const child = savedWildFireball(result)
  const ready = result?.action === 'ready_action' || result?.type === 'ready_action_declared'
    || result?.dice_result?.type === 'ready_action_declared' || result?.log_dice_result?.type === 'ready_action_declared'
  const targets = result?.target_results || result?.aoe_results || result?.dice_result?.target_results
  return Boolean(ready && child && Array.isArray(targets) && Array.isArray(child.target_results)
    && JSON.stringify(targets) === JSON.stringify(child.target_results))
}

export function wildFireballTargetStates(result) {
  const child = savedWildFireball(result)
  return wildFireballApplied(child) && !wildFireballReadyAlias(result) && Array.isArray(child.target_results) ? child.target_results : []
}

export function wildFireballRolls(result) {
  const child = savedWildFireball(result)
  if (!wildFireballApplied(child)) return []
  return [child.dice?.base_roll, ...(child.dice?.extra_rolls || []), ...(child.dice?.crit_rolls || [])]
    .filter(roll => roll && typeof roll.notation === 'string' && Array.isArray(roll.rolls) && Number.isFinite(roll.total))
}
