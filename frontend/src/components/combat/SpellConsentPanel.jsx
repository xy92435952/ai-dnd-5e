import { consentStatusLabels } from '../../utils/spellConsent'
import './SpellConsentPanel.css'

export default function SpellConsentPanel({ combat, command, disabled = false }) {
  const consents = combat?.spell_consents || []
  if (!consents.length && !command.needsRecovery && !command.error) return null
  const blocked = disabled || command.busy || command.needsRecovery
  return <section className="spell-consent-panel" aria-label="施法意愿">
    <h3>施法意愿</h3>
    <p>同意仅对本场战斗中的指定施法者生效，可随时撤回。确认不占动作或反应，也不会自动施法。撤回只阻止后续施放，已生效法术按原规则结束。</p>
    {command.error && <p role="alert">{command.error}</p>}
    {command.needsRecovery && <button type="button" disabled={disabled || command.busy}
      onClick={() => command.execute()}>确认上次意愿操作</button>}
    <div className="spell-consent-list">
      {consents.map(item => <div key={item.id} className="spell-consent-entry">
        <span>{item.caster_name} → {item.target_name} · 石皮术 · {consentStatusLabels[item.status]}</span>
        {item.can_decide && <div className="spell-consent-buttons">
          {item.status !== 'accepted' && <button type="button" disabled={blocked}
            onClick={() => command.execute({ caster_id: item.caster_id, target_id: item.target_id,
              action: 'accept', expected_version: item.version })}>本场战斗内允许</button>}
          {item.status === 'pending' && <button type="button" disabled={blocked}
            onClick={() => command.execute({ caster_id: item.caster_id, target_id: item.target_id,
              action: 'decline', expected_version: item.version })}>拒绝</button>}
          {item.status === 'accepted' && <button type="button" disabled={blocked}
            onClick={() => command.execute({ caster_id: item.caster_id, target_id: item.target_id,
              action: 'revoke', expected_version: item.version })}>撤回同意</button>}
        </div>}
      </div>)}
    </div>
  </section>
}
