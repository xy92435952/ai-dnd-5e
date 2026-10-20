export default function CombatTacticalContextPanel({ context }) {
  if (!context?.hasContext) return null

  const progress = context.objectiveProgress
  const objective = progress?.title || context.objectives?.[0] || '守住阵地'
  const terrain = compactLabel([
    context.cover?.[0],
    context.terrain?.[0],
  ]) || '开阔地'
  const hazard = context.hazards?.[0] || (context.counts?.hazard ? '已标记危险' : '无')
  const balance = compactLabel([
    context.difficulty && difficultyLabel(context.difficulty),
    context.targetDifficulty && `目标 ${difficultyLabel(context.targetDifficulty)}`,
    context.environmentAdjustedDifficulty && `环境 ${difficultyLabel(context.environmentAdjustedDifficulty)}`,
  ])
  const tacticalPills = buildTacticalPills(context)

  return (
    <aside className="tactical-context-panel" aria-label="战术上下文">
      {progress && <div role="status" className="tactical-objective-progress">
        <strong>{progress.title} · {progress.current}/{progress.target}{progress.phase === 'hold' || progress.kind === 'hold_rounds' ? ' 整轮' : ' 人已到达'}</strong>
        <p>{progress.condition_met && '当前条件已满足。'}{progress.phase === 'hold' || progress.kind === 'hold_rounds'
          ? (progress.kind === 'hold_then_reach' ? '出口尚未开放，撑过指定整轮后全队撤离。' : '至少一名同伴保持行动能力，撑过指定整轮。')
          : '出口开放：参战队员需保持行动能力并同时到达目标区域。'}
          {progress.scope === 'automatic' ? '达成后自动结算。' : '本阶段只追踪进度，战斗结束与奖励仍按现有规则处理。'}
          {progress.deadline_round && `期限：第 ${progress.deadline_round} 轮结束前。`}</p>
      </div>}
      <details className="tactical-details-disclosure">
      <summary>查看地形与敌人情报</summary>
      <div className="tactical-context-head">
        <span>战术</span>
        <b>{context.title}</b>
      </div>
      <div className="tactical-context-grid" role="list" aria-label="战术核心指标">
        <ContextMetric label="目标" value={objective} />
        <ContextMetric label="地形" value={terrain} />
        <ContextMetric label="风险" value={hazard} />
        <ContextMetric label="强度" value={balance || '未知'} />
      </div>
      {context.detailGroups?.length > 0 && (
        <div className="tactical-context-details" role="list" aria-label="战术要素明细">
          {context.detailGroups.map(group => (
            <div
              key={group.key}
              role="listitem"
              aria-label={`${group.label}：${group.value}`}
              title={group.title}
            >
              <span>{group.label}</span>
              <b>{group.value}</b>
            </div>
          ))}
        </div>
      )}
      <div className="tactical-context-pills" role="list" aria-label="战术计数">
        {tacticalPills.map(pill => (
          <span key={pill.key} role="listitem" aria-label={pill.label}>{pill.label}</span>
        ))}
      </div>
      </details>
    </aside>
  )
}

function ContextMetric({ label, value }) {
  return (
    <div role="listitem" aria-label={`${label}：${value}`}>
      <span>{label}</span>
      <b>{value}</b>
    </div>
  )
}

function buildTacticalPills(context = {}) {
  const pills = [
    { key: 'cover', label: `掩护 ${context.counts?.cover || 0}` },
    { key: 'difficult', label: `困难地形 ${context.counts?.difficult || 0}` },
    { key: 'hazard', label: `危险 ${context.counts?.hazard || 0}` },
    { key: 'objective', label: `目标点 ${context.counts?.objective || 0}` },
  ]

  if (context.roleSummary) pills.push({ key: 'roles', label: context.roleSummary })
  if (context.environmentPressure) pills.push({ key: 'environment', label: `环境 ${pressureLabel(context.environmentPressure)}` })
  if (context.stagedCount > 0) pills.push({ key: 'staged', label: `预置 ${context.stagedCount}` })

  return pills
}

function compactLabel(parts) {
  return parts.filter(Boolean).join(' / ')
}

function difficultyLabel(value) {
  const normalized = String(value || '').trim().toLowerCase()
  return ({
    easy: '简单',
    medium: '中等',
    hard: '困难',
    deadly: '致命',
  })[normalized] || String(value || '')
}

function pressureLabel(value) {
  const normalized = String(value || '').trim().toLowerCase()
  return ({
    low: '低压',
    light: '低压',
    moderate: '中压',
    medium: '中压',
    heavy: '高压',
    severe: '严峻',
  })[normalized] || String(value || '')
}
