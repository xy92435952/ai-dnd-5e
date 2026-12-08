import Sprite from '../Sprite'
import EntityMedallion from '../EntityMedallion'
import TokenMark from '../TokenMark'
import { entityVisual, tokenLifeLabel } from '../../utils/entityVisual'
import { portraitAsset } from '../../utils/characterArt'
import { getCombatLifeState, isCombatEntityDead } from '../../utils/combat'

export default function IsoUnit({ ent, entId, playerId, isCurTurn, isTarget, isHelpTarget = false, tokenLabel = '', feedback }) {
  const lifeState = getCombatLifeState(ent)
  const dead = isCombatEntityDead(ent)
  const hpPct = Math.max(0, Math.min(100, (ent.hp_current / (ent.hp_max || 1)) * 100))
  const visual = entityVisual(ent)
  return (
    <div
      className={`iso-unit ${ent.is_enemy ? 'enemy' : (entId === playerId ? 'player' : 'ally')} ${isCurTurn ? 'active' : ''} ${isHelpTarget ? 'help-target' : ''} ${(ent.hp_current / (ent.hp_max || 1)) < .34 ? 'low' : ''} life-${lifeState}`}
      data-entity-id={entId}
    >
      <div className="base" />
      {feedback && <span key={feedback.id} className={`token-action-feedback feedback-${feedback.kind}`} aria-hidden="true">{feedback.text}</span>}
      <div className="token-foot" aria-hidden="true" />
      <div className="sprite-wrap">
        {visual.sprite && !portraitAsset(ent) ? <Sprite kind={visual.sprite} size={44} dead={dead} dim={lifeState === 'dying' || lifeState === 'stable'} /> : <EntityMedallion entity={ent} size="sm" lifeState={lifeState} showLifeMarker={false} />}
      </div>
      {tokenLabel && <span className="token-code iso-token-code" data-side={ent.is_enemy ? 'enemy' : 'ally'}>{tokenLabel}</span>}
      {isCurTurn && <span className="token-turn-marker" title="当前回合"><TokenMark kind="current" /></span>}
      {isTarget && <TokenMark kind="target" className="token-target-corners" />}
      {lifeState === 'surrendered' && <span className="token-life-marker truce-mark" title="已投降">降</span>}
      {lifeState === 'unconscious' && <span className="token-life-marker" title="已击晕"><TokenMark kind="stable" /></span>}
      {!['alive', 'surrendered', 'unconscious'].includes(lifeState) && <span className="token-life-marker" title={tokenLifeLabel(lifeState)}><TokenMark kind={lifeState} /></span>}
      <div className="micro-hp">
        <div
          className="iso-unit-hp-fill"
          style={{ '--iso-unit-hp-width': `${hpPct}%` }}
        />
      </div>
      {isTarget && <div className="target-ring" />}
      {isHelpTarget && <div className="target-ring help-ring" />}
    </div>
  )
}
