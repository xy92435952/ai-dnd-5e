export function requiresSpellConsent(spell) {
  return spell?.identity?.spell_id === '5e_2014:spell:stoneskin'
    || ['Stoneskin', '石皮', '石皮术'].includes(spell?.name_en || spell?.name)
}

export function findSpellConsent(combat, casterId, targetId) {
  return combat?.spell_consents?.find(item => item.spell_id === '5e_2014:spell:stoneskin'
    && item.caster_id === casterId && item.target_id === targetId)
}

export const consentStatusLabels = {
  pending: '等待目标确认', accepted: '目标已同意', declined: '目标已拒绝',
  revoked: '目标已撤回同意', expired: '控制关系已改变，需重新确认',
}

export function spellConsentReason(spell, combat, casterId, targetId) {
  if (!requiresSpellConsent(spell) || !targetId || casterId === targetId) return ''
  if (combat?.entities?.[targetId]?.is_enemy) return '非队伍生物的意愿流程尚未开放'
  const consent = findSpellConsent(combat, casterId, targetId)
  return consent?.status === 'accepted' ? '' : `${consentStatusLabels[consent?.status] || '需要目标明确同意'}；确认意愿不消耗动作或资源。`
}
