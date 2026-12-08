import { buildCombatPreviewRows } from '../../utils/combat'
import { buildCombatRuleTags } from '../../utils/combatRuleTags'
import { formatTacticalRole, getTacticalRoleHint } from '../../utils/combatTacticalContext'
import { buildConditionImpactTags, buildConditionSummaries } from '../../utils/conditionRules'
import { buildEnemyInspectModel } from '../../utils/enemyInspect'
import EntityMedallion from '../EntityMedallion'
import { getCombatLifeState } from '../../utils/combat'
import CharacterPortrait from '../CharacterPortrait'
import { portraitAsset } from '../../utils/characterArt'

export default function TargetCard({
  entity,
  prediction,
  canInspect = false,
  inspectBusy = false,
  onInspect = null,
  tokenLabel = '',
  tacticalActions,
}) {
  if (!entity) return null

  const rows = buildCombatPreviewRows({ prediction, target: entity })
  const ruleTags = buildCombatRuleTags(prediction, entity)
  const inspect = buildEnemyInspectModel(entity)
  const badges = buildTargetBadges(entity, prediction)
  const conditionImpactTags = buildConditionImpactTags(entity.conditions || [], entity.condition_durations || {})
  const wrapClassName = inspect ? 'target-card-wrap has-inspect' : 'target-card-wrap'
  const hpMax = Number(entity.hp_max || 0)
  const hpCurrent = Number(entity.hp_current ?? 0)
  const hpPercent = Number(Math.max(0, Math.min(100, (hpCurrent / (hpMax || 1)) * 100)).toFixed(2))
  const targetRoleLabel = entity.is_enemy ? '敌人' : entity.is_companion ? '队友' : '友方'

  return (
    <div className={wrapClassName}>
      <section className="target-card" aria-label={`当前目标 ${entity.name}`}>
        <div className="target-head">
          <EntityMedallion entity={entity} size="sm" lifeState={getCombatLifeState(entity)} />
          <div className="target-head-identity">
            <div className="target-head-title-row">
              <span className="name">{entity.name}</span>
              {tokenLabel && <span className="token-code" data-side={entity.is_enemy ? 'enemy' : 'ally'}>{tokenLabel}</span>}
              <span className="tag">{targetRoleLabel}</span>
            </div>
            <span className="target-head-sub">HP {entity.hp_current}/{entity.hp_max}</span>
          </div>
          <div className="target-ac-shield" aria-hidden="true" title={`护甲等级 ${entity.ac}`}>
            <small>AC</small>
            <b>{entity.ac}</b>
          </div>
        </div>
        {tacticalActions}
        <div className="target-summary-strip" role="list" aria-label={`目标摘要 ${entity.name}`}>
          {badges.map(badge => (
            <span
              key={`${badge.tone}-${badge.label}`}
              className={badge.tone || ''}
              role="listitem"
              aria-label={badge.title ? `${badge.label}：${badge.title}` : badge.label}
              title={badge.title || ''}
            >
              {badge.label}
            </span>
          ))}
        </div>
        <div
          className="target-hp-bar"
          role="meter"
          aria-label={`${entity.name} 生命值 ${hpCurrent}/${hpMax || '?'}`}
          aria-valuemin={0}
          aria-valuemax={hpMax || undefined}
          aria-valuenow={hpMax ? Math.max(0, Math.min(hpCurrent, hpMax)) : undefined}
          aria-valuetext={`${hpCurrent}/${hpMax || '?'} HP`}
        >
          <div
            className="target-hp-fill"
            style={{ '--target-hp-width': `${hpPercent}%` }}
          />
        </div>
        <div className="hit-pred">
          <span>HP <b>{entity.hp_current}/{entity.hp_max}</b> / AC <b>{entity.ac}</b></span>
        </div>

        {ruleTags.length > 0 && (
          <div className="target-rule-tags" role="list" aria-label={`攻击规则标签 ${entity.name}`}>
            {ruleTags.map(tag => (
              <span
                key={tag.key}
                className={tag.tone || ''}
                role="listitem"
                aria-label={tag.title ? `${tag.label}：${tag.title}` : tag.label}
                title={tag.title}
              >
                {tag.label}
              </span>
            ))}
          </div>
        )}

        {conditionImpactTags.length > 0 && (
          <div className="target-condition-impacts" role="list" aria-label={`状态影响 ${entity.name}`}>
            {conditionImpactTags.map(tag => (
              <span
                key={tag.key}
                className={tag.tone || ''}
                role="listitem"
                aria-label={tag.title ? `${tag.label}：${tag.title}` : tag.label}
                title={tag.title}
              >
                {tag.label}
              </span>
            ))}
          </div>
        )}

        {rows.length > 0 && (
          <div className="target-preview" role="list" aria-label={`攻击预览 ${entity.name}`}>
            {rows.map(row => (
              <div
                key={`${row.label}-${row.value}`}
                className={`preview-row ${row.tone || ''}`}
                role="listitem"
                aria-label={`${row.label}：${row.value}`}
              >
                <span>{row.label}</span>
                <b>{row.value}</b>
              </div>
            ))}
          </div>
        )}

        {inspect && (
          <aside className="enemy-inspect-sheet" aria-label={`敌人检视 ${entity.name}`}>
            {portraitAsset(entity) && <details className="enemy-portrait-detail"><summary>查看目标立绘</summary><CharacterPortrait entity={entity} /></details>}
            <div className="enemy-inspect-head">
              <span>检视</span>
              <b>{inspect.revealLabel}</b>
            </div>
            <div className="enemy-inspect-grid" role="list" aria-label={`检视数值 ${entity.name}`}>
              {inspect.rows.map(row => (
                <div
                  key={row.label}
                  className={row.hidden ? 'hidden-stat' : ''}
                  role="listitem"
                  aria-label={`${row.label}：${row.value}`}
                >
                  <span>{row.label}</span>
                  <b>{row.value}</b>
                </div>
              ))}
            </div>
            <div className="enemy-inspect-lines" role="list" aria-label={`检视情报 ${entity.name}`}>
              <div className={inspect.actionsHidden ? 'hidden-stat' : ''} role="listitem" aria-label={`动作：${inspect.actions}`}>
                <span>动作</span>
                <b>{inspect.actions}</b>
              </div>
              <div className={inspect.traitsHidden ? 'hidden-stat' : ''} role="listitem" aria-label={`特性：${inspect.traits}`}>
                <span>特性</span>
                <b>{inspect.traits}</b>
              </div>
              <div className={inspect.tacticsHidden ? 'hidden-stat' : ''} role="listitem" aria-label={`战术：${inspect.tactics}`}>
                <span>战术</span>
                <b>{inspect.tactics}</b>
              </div>
            </div>
            {onInspect && (
              <div className="enemy-inspect-actions" role="group" aria-label={`检视操作 ${entity.name}`}>
                <button
                  className="btn-fantasy"
                  disabled={!canInspect || inspectBusy}
                  title="用察觉检视敌人态势"
                  aria-label={`用察觉检视 ${entity.name}`}
                  onClick={() => onInspect('perception')}
                >
                  察觉
                </button>
                <button
                  className="btn-fantasy"
                  disabled={!canInspect || inspectBusy}
                  title="用调查分析敌人信息"
                  aria-label={`用调查分析 ${entity.name}`}
                  onClick={() => onInspect('investigation')}
                >
                  调查
                </button>
              </div>
            )}
          </aside>
        )}
      </section>
    </div>
  )
}

function buildTargetBadges(entity = {}, prediction = null) {
  const badges = [
    { label: entity.is_enemy ? '敌人' : entity.is_companion ? '队友' : '友方', tone: entity.is_enemy ? 'danger' : 'good' },
    { label: targetHealthLabel(entity), tone: targetHealthTone(entity) },
  ]

  const tacticalRoleBadge = buildTacticalRoleBadge(entity)
  if (tacticalRoleBadge) badges.push(tacticalRoleBadge)

  if (entity.ac !== null && entity.ac !== undefined) badges.push({ label: `AC ${entity.ac}` })
  if (prediction?.hit_rate !== null && prediction?.hit_rate !== undefined) {
    badges.push({ label: `命中 ${formatHitRate(prediction.hit_rate)}`, tone: prediction.advantage ? 'good' : prediction.disadvantage ? 'bad' : '' })
  }

  const conditions = buildConditionSummaries(entity.conditions || [], entity.condition_durations || {})
  for (const condition of conditions.slice(0, 2)) {
    badges.push({
      label: condition.label,
      tone: condition.tone === 'buff' ? 'good' : 'bad',
      title: condition.title,
    })
  }

  if (conditions.length > 2) {
    badges.push({
      label: `+${conditions.length - 2} 状态`,
      tone: 'bad',
      title: conditions.slice(2).map(condition => condition.title).join(' / '),
    })
  }
  return badges
}

function buildTacticalRoleBadge(entity = {}) {
  if (!entity.is_enemy || !entity.tactical_role) return null
  const role = formatTacticalRole(entity.tactical_role)
  const hint = getTacticalRoleHint(entity.tactical_role)
  return {
    label: role,
    tone: 'warning',
    title: `战术定位：${role}。${hint || '观察其行动模式来判断优先级。'}`,
  }
}

function targetHealthLabel(entity = {}) {
  const current = Number(entity.hp_current ?? 0)
  const max = Number(entity.hp_max || 0)
  if (current <= 0) return entity.is_enemy ? '已击败' : '倒地'
  if (!max) return '生命未知'
  const pct = current / max
  if (pct <= 0.25) return '危急'
  if (pct <= 0.5) return '重伤'
  if (pct < 1) return '受伤'
  return '健康'
}

function targetHealthTone(entity = {}) {
  const current = Number(entity.hp_current ?? 0)
  const max = Number(entity.hp_max || 0)
  if (current <= 0) return 'dead'
  if (!max) return ''
  const pct = current / max
  if (pct <= 0.25) return 'bad'
  if (pct <= 0.5) return 'warning'
  return 'good'
}

function formatHitRate(value) {
  const number = Number(value)
  if (Number.isNaN(number)) return '--'
  return `${Math.round((number <= 1 ? number * 100 : number))}%`
}
