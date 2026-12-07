import React, { useRef, useState } from 'react'
import SpellPointPicker from './SpellPointPicker'
import TacticalSkillIcon from '../TacticalSkillIcon'
import { SKILL_INFO } from '../../data/combat'
import { buildCombatPreviewRows, getSkillUnavailableReason, skillRequiresTarget } from '../../utils/combat'
import { buildCombatRuleTags } from '../../utils/combatRuleTags'
import { buildConditionImpactTags } from '../../utils/conditionRules'

const SKILL_KIND_LABELS = {
  attack: '攻击',
  spell: '法术',
  action: '动作',
  bonus: '附赠',
  move: '移动',
  item: '物品',
  free: '免费',
}

const PREDICTED_ATTACK_SKILLS = new Set(['atk', 'sneak', 'smite', 'firebolt', 'sacred_flame'])

export default function CombatHudSkillBar({
  skillBar,
  combat,
  session,
  character = null,
  entities = {},
  selectedTarget,
  turnState,
  prediction = null,
  onSkillClick,
  isPlayerTurn,
  isProcessing = false,
  syncBlocked = false,
}) {
  const [selectedSkill, setSelectedSkill] = useState(null)
  const [selectedForm, setSelectedForm] = useState('')
  const [selectedPoint, setSelectedPoint] = useState('')
  const [selectedWeapon, setSelectedWeapon] = useState('')
  const [selectedShove, setSelectedShove] = useState('prone')
  const [executionError, setExecutionError] = useState('')
  const executingRef = useRef(false)
  const selectedTargetEntity = entities[selectedTarget]
  const selectedTargetRuleTags = selectedTargetEntity && prediction
    ? buildCombatRuleTags(prediction, selectedTargetEntity)
    : []
  const attackPreviewSummary = buildAttackPreviewSummary({
    prediction,
    target: selectedTargetEntity,
    ruleTags: selectedTargetRuleTags,
  })
  const skillViews = skillBar.map(s => {
    const canUsePrediction = PREDICTED_ATTACK_SKILLS.has(s.k)
    const stats = buildCombatPreviewRows({
      prediction: canUsePrediction ? prediction : null,
      skill: s,
      player: character || session?.player,
      target: selectedTargetEntity,
    })
    const ruleTags = canUsePrediction
      ? buildCombatRuleTags(prediction, selectedTargetEntity)
      : []
    const info = SKILL_INFO[s.k] || {}
    const rescueIssue = s.k === 'rescue_drag' && selectedTarget && (selectedTargetEntity?.is_enemy || Number(selectedTargetEntity?.hp_current || 0) > 0 || Number(selectedTargetEntity?.death_saves?.failures || 0) >= 3) ? '请选择活着的倒地同伴' : ''
    const unavailableReason = rescueIssue || getSkillUnavailableReason({
      skill: s,
      turnState,
      actor: character || session?.player,
      isPlayerTurn,
      syncBlocked,
      isProcessing,
      selectedTarget,
    })
    return {
      skill: s,
      stats,
      ruleTags,
      info,
      unavailableReason,
      canUse: !unavailableReason,
    }
  })
  const blockerSummary = buildSkillBlockerSummary(skillViews)
  const chosen = skillViews.find(view => view.skill.k === selectedSkill)
  const targetStep = !chosen ? '' : chosen.skill.k === 'help'
    ? '下一步：在战场点击要协助的友方，或选择相邻且处于魔法睡眠的生物。唤醒消耗一个动作。'
    : chosen.skill.kind === 'spell'
      ? '下一步：在施法面板确认法术、目标或范围。'
      : skillRequiresTarget(chosen.skill)
        ? `目标：${selectedTargetEntity?.name || '未选择目标'}${selectedTargetEntity?.is_enemy ? '（敌方）' : ''}`
        : '此行动不需要预先选择战场目标。'
  const choose = skill => {
    setSelectedSkill(skill.k)
    setSelectedForm(skill.form_choices?.[0]?.value || '')
    setSelectedWeapon(skill.weapon_choices?.[0]?.value || '')
    setSelectedShove('prone')
    setSelectedPoint('')
    setExecutionError('')
  }
  const execute = async () => {
    if (!chosen?.canUse || executingRef.current || (chosen.skill.requires_destination && !selectedPoint)) return
    executingRef.current = true
    setExecutionError('')
    try {
      const params = { ...chosen.skill,
        ...(chosen.skill.form_choices?.length ? { form_name: selectedForm } : {}),
        ...(chosen.skill.requires_destination ? { destination: selectedPoint } : {}),
        ...(chosen.skill.weapon_choices?.length ? { weapon_id: selectedWeapon } : {}),
        ...(chosen.skill.k === 'shove' ? { shove_type: selectedShove } : {}),
      }
      await onSkillClick(params)
      setSelectedSkill(null)
    }
    catch (error) { setExecutionError(error.message || '行动未确认，请检查战斗状态后重试') }
    finally { executingRef.current = false }
  }

  return (
    <section className="combat-skill-panel" aria-label="战斗技能栏" onKeyDown={event => {
      if (event.ctrlKey || event.metaKey || event.altKey || event.repeat || event.target.closest('input, textarea, select, [contenteditable="true"]')) return
      const skill = skillBar.find(entry => String(entry.key) === event.key)
      if (skill) { event.preventDefault(); choose(skill) }
    }}>
      <div className="skill-bar" role="list" aria-label="可用战斗技能">
        {skillViews.map(({ skill: s, unavailableReason, canUse }) => {
          return (
            <div
              key={s.k}
              className={`slot-key ${s.kind} ${!canUse ? 'used' : ''} ${selectedSkill === s.k ? 'selected' : ''}`}
              role="button"
              tabIndex={0}
              onClick={() => choose(s)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault()
                  choose(s)
                }
              }}
              title={unavailableReason || s.label || ''}
              aria-disabled={!canUse}
              aria-pressed={selectedSkill === s.k}
              aria-controls="combat-action-preview"
              aria-label={skillButtonLabel(s, unavailableReason)}
            >
              <span className="hot">{s.key}</span>
              <span className="glyph"><TacticalSkillIcon skillKey={s.k} kind={s.kind} /></span>
              <span className="skill-visible-name">{s.label || '技能'}</span>
              {s.cost && <span className="cost">{String(s.cost).split('·')[0]}</span>}


            </div>
          )
        })}
      </div>
      <section className="combat-action-preview" id="combat-action-preview" aria-label="行动预览" data-has-selection={chosen ? 'true' : 'false'}>
        {chosen ? <>
          <div className="combat-action-preview-head"><strong>{chosen.skill.label}</strong><span>{SKILL_KIND_LABELS[chosen.skill.kind] || '行动'} · {chosen.skill.cost || '以规则结算为准'}</span></div>
          <p>{chosen.skill.desc || chosen.info.desc || chosen.skill.reason || '继续后按该行动的规则选择并结算。'}</p>
          <p>{targetStep}</p>
          {chosen.skill.k === 'shove' && <label>推撞方式
            <select value={selectedShove} onChange={event => setSelectedShove(event.target.value)}>
              <option value="prone">推倒</option>
              <option value="push">推开 5 尺</option>
            </select>
          </label>}
          {chosen.stats?.length > 0 && <dl className="combat-action-stats">{chosen.stats.map((row, index) => <div key={index}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}</dl>}
          {chosen.skill.form_choices?.length > 0 && <label>选择野兽形态
            <select aria-label="野兽形态" value={selectedForm} onChange={e=>setSelectedForm(e.target.value)}>
              {chosen.skill.form_choices.map(form=><option key={form.value} value={form.value}>{form.label} · {form.detail}</option>)}
            </select>
            <small>基础版默认见过这些陆地野兽；装备合并保留。扑倒、集群战术等特殊兽类特性待扩展。</small>
          </label>}
          {chosen.unavailableReason && <p role="status">{chosen.unavailableReason}</p>}
          {chosen.skill.weapon_choices?.length > 0 && <label>召回哪把武器 <select aria-label="召回哪把武器" value={selectedWeapon} onChange={e => setSelectedWeapon(e.target.value)}>
            {chosen.skill.weapon_choices.map((weapon, index) => <option key={weapon.value} value={weapon.value}>{index + 1}. {weapon.label}</option>)}
          </select></label>}
          {chosen.skill.requires_destination && <SpellPointPicker combat={combat}
            playerId={character?.id || session?.player?.id} teleport
            arcaneCharge={chosen.skill.k === 'arcane_charge'} value={selectedPoint} onChange={setSelectedPoint} />}
          {executionError && <p role="alert">{executionError}</p>}
          <div className="combat-action-preview-buttons">
            <button type="button" className="btn-gold" disabled={!chosen.canUse || isProcessing || syncBlocked || (chosen.skill.requires_destination && !selectedPoint)} onClick={execute}>继续：{chosen.skill.label}</button>
            <button type="button" className="btn-ghost" onClick={() => setSelectedSkill(null)}>取消选择</button>
          </div>
          <small>此按钮进入该行动的下一步；需要施法、选点或反应选择时会继续提示。</small>
        </> : <p className="combat-action-empty">查看行动 → 选择目标或位置 → 确认并执行。点击技能可查看说明，不会立即消耗资源。</p>}
      </section>
      {attackPreviewSummary && chosen && PREDICTED_ATTACK_SKILLS.has(chosen.skill.k) && (
        <div className="skill-rule-summary" aria-label="当前攻击预览">
          <b title={attackPreviewSummary.targetName}>{attackPreviewSummary.targetName}</b>
          <div role="list" aria-label="攻击预览标签">
            {attackPreviewSummary.chips.map(chip => (
              <span
                key={chip.key}
                className={chip.tone || ''}
                title={chip.title || chip.label}
                role="listitem"
                aria-label={chip.title || chip.label}
              >
                {chip.label}
              </span>
            ))}
          </div>
        </div>
      )}
      {blockerSummary && (
        <div className={`skill-blocker-summary ${blockerSummary.tone}`} role="status" aria-live="polite" aria-label="技能限制提示">
          <b>限制</b>
          <span>{blockerSummary.text}</span>
        </div>
      )}
    </section>
  )
}

function buildAttackPreviewSummary({ prediction = null, target = null, ruleTags = [] } = {}) {
  if (!prediction || !target) return null

  const chips = []
  if (prediction.hit_rate !== null && prediction.hit_rate !== undefined) {
    chips.push({
      key: 'hit-rate',
      label: `命中 ${formatPercent(prediction.hit_rate)}`,
      tone: prediction.advantage ? 'good' : prediction.disadvantage ? 'bad' : '',
      title: `对 ${target.name || '目标'} 的预计命中率。`,
    })
  }

  for (const tag of ruleTags.slice(0, 4)) {
    chips.push(tag)
  }

  const conditionTags = buildConditionImpactTags(target.conditions || [], target.condition_durations || {})
    .map(tag => ({
      ...tag,
      key: `condition-${tag.key}`,
    }))
  const remainingSlots = Math.max(0, 6 - chips.length)
  for (const tag of conditionTags.slice(0, remainingSlots)) {
    chips.push(tag)
  }

  if (!chips.length) return null
  return {
    targetName: target.name || '目标',
    chips,
  }
}

function buildSkillBlockerSummary(skillViews = []) {
  const blocked = skillViews.filter(view => view.unavailableReason)
  if (!blocked.length) return null

  const byReason = new Map()
  blocked.forEach(view => {
    const list = byReason.get(view.unavailableReason) || []
    list.push(view.skill?.label || view.skill?.k || '技能')
    byReason.set(view.unavailableReason, list)
  })

  const reason = [...byReason.keys()].sort((a, b) => reasonPriority(a) - reasonPriority(b))[0]
  const labels = byReason.get(reason) || []
  const shown = labels.slice(0, 3).join('、')
  const more = labels.length > 3 ? ` 等 ${labels.length} 项` : ''
  return {
    tone: reason.includes('选择目标') ? 'warn' : 'blocked',
    text: `${reason}：${shown}${more}`,
  }
}

function reasonPriority(reason = '') {
  const priorities = [
    '等待战斗同步恢复',
    '等待你的回合',
    '正在结算上一项动作',
    '本回合动作已使用',
    '本回合附赠动作已使用',
    '本回合移动力已用尽',
    '需要先完成主手攻击',
    '需要先选择目标',
    '本回合反应已使用',
  ]
  const index = priorities.findIndex(item => reason.includes(item))
  return index >= 0 ? index : priorities.length
}

function skillButtonLabel(skill = {}, unavailableReason = '') {
  const status = unavailableReason || '可用'
  const cost = skill.k === 'spell' ? '，打开后选择法术与环级' : skill.cost ? `，消耗 ${skill.cost}` : ''
  const key = skill.key ? `，栏内按键 ${skill.key}` : ''
  return `${skill.label || '技能'}：${status}${cost}${key}`
}

function formatPercent(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return '--'
  return `${Math.round((number <= 1 ? number * 100 : number))}%`
}
