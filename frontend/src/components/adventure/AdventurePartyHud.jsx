import EntityMedallion from '../EntityMedallion'
import { characterHealth, characterIdentity } from '../../utils/adventurePresentation'
import { isBanished } from '../../utils/banishment'
import { sceneAbsenceLabel, isSceneAbsent } from '../../utils/scenePresence'

export default function AdventurePartyHud({ allMembers, activeId, controllers = {}, onOpenCharacter }) {
  return (
    <div className="party-hud" role="list" aria-label="冒险队伍状态">
      {allMembers.map((p, idx) => {
        const { max: hpMax, percent: pct } = characterHealth(p)
        const tone = pct < 34 ? 'low' : pct < 67 ? 'mid' : ''
        const away = isSceneAbsent(p)
        const awayLabel = sceneAbsenceLabel(p)
        const active = !away && (activeId ? p.id === activeId : p.isPlayer)
        const hpLabel = `${p.name} HP ${p.hp_current}/${hpMax}`
        const slotLabel = `${p.name}${active ? ' 当前角色' : ''}，${hpLabel}${away ? `，${awayLabel}` : ''}`
        const canOpenCharacter = Boolean(p.id && onOpenCharacter)
        return (
          <div key={p.id || idx} className="party-slot-item" role="listitem">
            <button
              type="button"
              className="party-slot-action"
              title={away ? `${awayLabel}；角色仍在队伍中，可查看角色卡。请切换至在场队员继续冒险。` : hpLabel}
              aria-label={slotLabel}
              aria-current={active ? 'true' : undefined}
              disabled={!canOpenCharacter}
              onClick={() => canOpenCharacter && onOpenCharacter(p.id)}
            >
            <div className={`party-slot ${active ? 'active' : ''} ${tone}`} aria-hidden="true">
              <div className="frame" />
              <div className="party-slot-avatar">
                <EntityMedallion entity={p} size="sm" wounded={pct < 34} />
                {pct > 0 && pct <= 25 && <span className="avatar-crack" />}
              </div>
              <div className="hp-micro" aria-hidden="true">
                <div className="party-slot-hp-fill" style={{ '--party-slot-hp-width': `${pct}%` }} />
              </div>
            </div>
              <span className="party-card-copy" aria-hidden="true"><strong>{p.name}</strong><span>{characterIdentity(p)}</span>
                <span className="party-card-meta">{controllers[p.id]?.kind === 'ai' ? 'AI 托管' : controllers[p.id]?.kind === 'human' ? '真人控制' : '队伍成员'}{active ? ' · 当前行动' : ''}</span>
                {away && <span className="party-card-meta">{awayLabel}{isBanished(p) ? ' · 不在当前场景' : ''}</span>}
              </span>
              <span className="party-slot-hp-label">{hpLabel}</span>
            </button>
          </div>
        )
      })}
    </div>
  )
}
