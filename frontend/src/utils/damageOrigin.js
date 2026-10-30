import { localizedDamageType } from './combatHazards'

export function damageOriginWarnings(components) {
  if (!Array.isArray(components)) return []
  return components.flatMap(component => {
    const amount = component?.unverified_origin_damage
    if (!Number.isFinite(amount) || amount <= 0) return []
    const kind = localizedDamageType(component.damage_type) || '伤害'
    return [`${kind}中有 ${amount} 点伤害未注明是否属于魔法；此次未套用要求非魔法来源的防护。`]
  })
}
