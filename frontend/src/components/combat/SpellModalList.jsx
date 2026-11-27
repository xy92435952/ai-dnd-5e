import React from 'react'
import { isBanishment } from '../../utils/banishment'
import { isArmorOfAgathys } from '../../utils/armorOfAgathys'
import { isFireBolt, fireBoltObject } from '../../utils/fireBolt'
import { isBlight, blightPlant } from '../../utils/blightPlants'
import { requiresSpellConsent } from '../../utils/spellConsent'
import RuleSupportNote from '../RuleSupportNote'
import { SpellIcon, HeartIcon } from '../Icons'
import { buildConditionImpactTags } from '../../utils/conditionRules'
import { buildSpellAttackDefenseSummary, buildSpellSaveDefenseSummary } from '../../utils/spellCastPlan'
import { buildSpellRuleBadges, buildSpellRulePreview, spellRuleDamageOutput } from '../../utils/spellRuleBadges'
import { spellMaterialReason, spellMaterialSummary } from '../../utils/spellMaterials'

export default function SpellModalList({
  level,
  shownSpells,
  cantrips,
  caster = null,
  combat = null,
  playerId = null,
  selectedTarget = null,
  fireBoltObjectId = null,
  blightPlantId = null,
  selectedSpell,
  metamagic,
  setSelectedSpell,
  onSpellHover,
}) {
  const listStatus = level === 0 ? '未习得戏法' : '当前法术位不足或无可用法术'
  const selectSpell = (spell, isSelected) => {
    setSelectedSpell(isSelected ? null : spell)
  }
  const handleSpellKeyDown = (event, spell, isSelected) => {
    if (event.key !== 'Enter' && event.key !== ' ') return
    event.preventDefault()
    selectSpell(spell, isSelected)
  }

  if (shownSpells.length === 0) {
    return (
      <div className="spell-modal-list spell-modal-list-empty" role="status" aria-label="法术列表状态">
        {listStatus}
      </div>
    )
  }

  return (
    <div className="spell-modal-list" role="listbox" aria-label="可选法术">
      {shownSpells.map(spell => {
        const isSel = selectedSpell?.name === spell.name
        const isCantrip = spell.level === 0 || cantrips?.includes(spell.name)
        const spellType = String(spell.type || '').toLowerCase()
        const toneClass = isCantrip ? 'is-cantrip' : spellType === 'heal' ? 'is-heal' : 'is-damage'
        const badges = buildSpellRuleBadges(spell, { isCantrip })
        const previewRows = buildSpellRulePreview(spell, { caster })
        const objectId = isSel && isFireBolt(spell) ? fireBoltObjectId : null
        const object = objectId ? fireBoltObject(combat, objectId) : null
        const plantId = isSel && isBlight(spell) ? blightPlantId : null
        const plant = plantId ? blightPlant(combat, plantId) : null
        const targetFit = plantId ? [{ key: 'plant-target',
          label: plant ? `目标 ${plant.name || '植物'}（植物）` : '原植物已不在当前列表',
          tone: plant && !plant.withered ? 'good' : 'warning',
          title: '非魔法植物自动枯死；魔法植物进行体质劣势豁免并结算最大伤害。性质由服务器确认。' }]
          : objectId ? [{ key: 'object-target',
          label: object ? `目标 ${object.name || '物体'}（物体）` : '原物体已不在当前列表',
          tone: object ? 'good' : 'warning',
          title: '物体的防御与伤害由服务器结算；准备施法的移动生物仅作为触发者。' }]
          : buildSpellTargetFit(spell, { combat, playerId, selectedTarget })
        const spellOutput = spellType === 'damage' ? spellRuleDamageOutput(spell, caster) : spell.heal
        return (
          <div
            key={spell.name}
            role="option"
            aria-selected={isSel}
            aria-label={`${isSel ? '已选择' : '选择'} ${spell.name}`}
            tabIndex={0}
            className={`spell-modal-list-item ${toneClass} ${isSel ? 'selected' : ''}`}
            onClick={() => selectSpell(spell, isSel)}
            onKeyDown={(event) => handleSpellKeyDown(event, spell, isSel)}
            onMouseEnter={() => onSpellHover?.(spell)}
            onMouseLeave={() => onSpellHover?.(null)}
            onFocus={() => onSpellHover?.(spell)}
            onBlur={() => onSpellHover?.(null)}
          >
            <div className="spell-modal-list-head">
              <span className="spell-modal-list-name">
                {isCantrip
                  ? <SpellIcon size={12} className="spell-modal-list-icon is-cantrip" />
                  : spellType === 'heal'
                    ? <HeartIcon size={12} className="spell-modal-list-icon is-heal" />
                    : <SpellIcon size={12} className="spell-modal-list-icon is-damage" />}
                {spell.name}
                {isCantrip && <span className="spell-modal-list-cantrip">戏法</span>}
                {spell.learning_source === 'racial:high_elf' && <span className="spell-modal-list-cantrip">高等精灵 · 智力</span>}
                {spell.learning_source?.startsWith('pact:tome:') && <span className="spell-modal-list-cantrip">书契 · 魅力</span>}
              </span>
              {spellOutput && <span className="spell-modal-list-output">{spellOutput}</span>}
            </div>
            <div className="spell-rule-badges" role="list" aria-label={`法术规则 ${spell.name}`}>
              {badges.map(badge => (
                <span key={`${badge.key}-${badge.label}`} role="listitem">
                  {badge.label}
                </span>
              ))}
            </div>
            {targetFit.length > 0 && (
              <div className="spell-target-fit" role="list" aria-label={`目标适配 ${spell.name}`}>
                {targetFit.map(item => (
                  <span key={item.key} role="listitem" className={item.tone || ''} title={item.title || item.label}>
                    {item.label}
                  </span>
                ))}
              </div>
            )}
            {previewRows.length > 0 && (
              <div className="spell-rule-preview" role="list" aria-label={`法术预览 ${spell.name}`}>
                {previewRows.map(row => (
                  <span key={row.key} role="listitem">
                    <b>{row.label}</b>
                    {row.value}
                  </span>
                ))}
              </div>
            )}
            {spell.desc && <p className="spell-modal-list-desc">{spell.desc}</p>}
            {spell.material_component && <p className="spell-modal-list-desc is-material" aria-label={`施法材料 ${spell.name}`}>
              {spellMaterialReason(spell, caster, isSel ? metamagic : undefined) || spellMaterialSummary(spell)}
            </p>}
            <RuleSupportNote support={spell.support} expanded={isSel} />
          </div>
        )
      })}
    </div>
  )
}

function buildSpellTargetFit(spell = {}, { combat = null, playerId = null, selectedTarget = null } = {}) {
  if (spell?.support?.combat_mode === 'long_casting') return [{ key: 'long-casting', label: '在修复面板选破损',
    title: '物品与场景物体由修复面板列出，不使用棋盘上选中的攻击目标。' }]
  if (isBanishment(spell)) return [{ key: 'banishment-targets', label: '逐个选目标',
    title: '选择法术后在面板勾选目标；升环时可选择多个生物。' }]
  if (!spell) return []

  if (spell.teleport_range) return [{ key: 'teleport', label: '选空位', tone: 'warning', title: '在下方棋盘选择 30 尺内可见空位。' }]

  if (spell.aoe) {
    return [{
      key: 'aoe-placement',
      label: '选落点',
      tone: 'warning',
      title: '范围法术通过战场落点决定目标。',
    }]
  }

  const targetText = String(spell.target_type || spell.targetType || spell.target || '').toLowerCase()
  const type = String(spell.type || '').toLowerCase()
  const selected = selectedTarget ? combat?.entities?.[selectedTarget] : null
  const selectedName = selected?.name || selectedTarget || ''
  const selectedIsSelf = selectedTarget && String(selectedTarget) === String(playerId)
  const selectedIsEnemy = selected?.is_enemy === true
  const selectedConditionFit = buildSelectedTargetConditionFit(selected)
  const selectedDefenseFit = buildSelectedTargetDefenseFit(spell, { combat, playerId, selectedTarget })
  const wantsSelf = isArmorOfAgathys(spell) || /self|自身/.test(targetText)
  const wantsWilling = requiresSpellConsent(spell)
  const wantsAlly = !wantsWilling && (type === 'heal' || /ally|friend|willing|队友|友方/.test(targetText))
  const wantsEnemy = /enemy|hostile|foe|敌/.test(targetText)

  if (wantsSelf) {
    return [{
      key: 'self-target',
      label: '自身',
      tone: 'good',
      title: '此法术以施法者为目标。',
    }]
  }

  if (!selectedTarget) {
    return [{
      key: 'target-needed',
      label: wantsWilling ? '选自愿生物' : wantsAlly ? '选友方' : wantsEnemy ? '选敌方' : '选目标',
      tone: 'warning',
      title: '先在战场上选择一个适配目标。',
    }]
  }

  if (wantsAlly) {
    const fits = selectedIsSelf || selectedIsEnemy === false
    return [{
      key: fits ? 'target-fit' : 'target-mismatch',
      label: fits ? `目标 ${selectedName}` : '目标不匹配',
      tone: fits ? 'good' : 'bad',
      title: fits ? '当前目标可用于此法术。' : '当前选中敌方；治疗或友方法术需要队友或自己。',
    }, ...(fits ? selectedDefenseFit : []), ...(fits ? selectedConditionFit : [])]
  }

  if (wantsEnemy) {
    const fits = selectedIsEnemy
    return [{
      key: fits ? 'target-fit' : 'target-mismatch',
      label: fits ? `目标 ${selectedName}` : '目标不匹配',
      tone: fits ? 'good' : 'bad',
      title: fits ? '当前目标可用于此法术。' : '此法术明确要求敌方目标，当前选中友方。',
    }, ...(fits ? selectedDefenseFit : []), ...(fits ? selectedConditionFit : [])]
  }

  return selectedName
    ? [{
        key: 'target-fit',
        label: `目标 ${selectedName}`,
        tone: 'good',
        title: '当前已选择目标。',
      }, ...selectedDefenseFit, ...selectedConditionFit]
    : []
}

function buildSelectedTargetDefenseFit(spell, { combat = null, playerId = null, selectedTarget = null } = {}) {
  const summary = buildSpellSaveDefenseSummary({ spell, combat, playerId, targetId: selectedTarget })
    || buildSpellAttackDefenseSummary({ spell, combat, playerId, targetId: selectedTarget })
  return summary
    ? [{
        key: 'target-defense',
        label: summary.compactLabel,
        tone: summary.tone,
        title: summary.title,
      }]
    : []
}

function buildSelectedTargetConditionFit(selected = null) {
  return buildConditionImpactTags(selected?.conditions || [], selected?.condition_durations || {})
    .slice(0, 3)
    .map(tag => ({
      key: `condition-${tag.key}`,
      label: tag.label,
      tone: tag.tone,
      title: tag.title,
    }))
}
