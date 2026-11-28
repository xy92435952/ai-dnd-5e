import { findSpellConsent, consentStatusLabels } from '../../utils/spellConsent'

export default function SpellConsentRequest({ combat, casterId, targetId, command, disabled = false }) {
  if (!targetId || targetId === casterId) return null
  const consent = findSpellConsent(combat, casterId, targetId)
  return <div className="spell-consent-request" aria-label="请求施法意愿">
    <p>{consentStatusLabels[consent?.status] || '请先向目标请求施法意愿。'} 同意仅对本场战斗有效，可撤回。</p>
    {command?.error && <p role="alert">{command.error}</p>}
    {command && (!consent || consent.status === 'expired') && <button type="button"
      disabled={disabled || command.busy || command.needsRecovery}
      onClick={() => command.execute({ caster_id: casterId, target_id: targetId,
        action: 'request', expected_version: consent?.version || 0 })}>请求目标同意</button>}
    <p>请求不消耗资源，也不会自动施法。{combat?.entities?.[targetId]?.is_enemy
      ? '该生物会自行决定是否接受。' : '目标可在战场的“施法意愿”中回应。'}</p>
  </div>
}
