import { useEffect, useState } from 'react'
import { gameApi } from '../api/client'
import DisguiseAppearanceFields from './DisguiseAppearanceFields'
import { ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT } from '../utils/artificerInitiate'
import IllusionSoundScheduleFields, { IllusionAccompanyingSoundFields, IllusionSoundVolumeField } from './IllusionSoundScheduleFields'
import { MASK_OF_MANY_FACES, defaultDisguiseDraft, disguiseAppearanceError, parseDisguiseAppearance } from '../utils/disguise'
import {
  initialAccompanyingSoundDraft, initialMinorIllusionSoundDraft, minorIllusionDescriptionLimit,
  minorIllusionSoundVolumes, parseAccompanyingSound, parseMinorIllusionSoundSchedule, validMinorIllusionDescription,
} from '../utils/minorIllusion'
import './ExplorationApproachPanel.css'
import './ExplorationSleepPanel.css'

const spells = {
  'minor-illusion': { label: '次级幻象', effect: '声响或图像', prompt: '例如一串脚步声' },
  prestidigitation: { label: '魔法伎俩', effect: '清洁小物件', prompt: '例如让污痕慢慢褪去' },
  'mage-hand': { label: '法师之手', effect: '显现幽灵手', prompt: '例如手掌朝上' },
}
const axes = [['x', '横向格'], ['y', '纵向格'], ['z', '高度（尺）']]
const slotKey = slot => `${slot.resource}:${slot.level}`

function spellResourceLabel(slot) {
  if (slot.resource === MASK_OF_MANY_FACES) return '万面大师 · 随意施法'
  const label = slot.resource === 'magic_initiate' ? '魔法学徒'
    : slot.resource === ARTIFICER_INITIATE_FREE ? '奇械师入门免费施法'
    : slot.resource === ARTIFICER_INITIATE_SLOT ? `奇械师入门 · ${slot.level} 环法术位`
    : `${slot.level} 环法术位`
  return `${label}（剩 ${slot.remaining}）`
}

export default function ExplorationNarrativeCantripPanel({
  sessionId, characterId, userId, revision, disabled, onChanged, combatMode = false, combatRevision,
}) {
  const [view, setView] = useState(null)
  const [chosen, setChosen] = useState('')
  const [pointDraft, setPointDraft] = useState({})
  const [illusionMode, setIllusionMode] = useState('sound')
  const [illusionPresentation, setIllusionPresentation] = useState('model')
  const [illusionSoundDraft, setIllusionSoundDraft] = useState(initialMinorIllusionSoundDraft)
  const [illusionVolume, setIllusionVolume] = useState('normal')
  const [attachedSoundDraft, setAttachedSoundDraft] = useState(initialAccompanyingSoundDraft)
  const [objectId, setObjectId] = useState('')
  const [intent, setIntent] = useState('')
  const [disguiseSlotKey, setDisguiseSlotKey] = useState('')
  const [disguiseDraft, setDisguiseDraft] = useState(defaultDisguiseDraft)
  const [disguiseIntent, setDisguiseIntent] = useState('')
  const [disguiseMetamagic, setDisguiseMetamagic] = useState('')
  const [dispelSlotLevel, setDispelSlotLevel] = useState('')
  const [dispelTargetId, setDispelTargetId] = useState('')
  const [laughterSlotKey, setLaughterSlotKey] = useState('')
  const [laughterTargetId, setLaughterTargetId] = useState('')
  const [healingSlotKey, setHealingSlotKey] = useState('')
  const [healingTargetId, setHealingTargetId] = useState('')
  const [healingMetamagic, setHealingMetamagic] = useState('')
  const [secondHealingTargetId, setSecondHealingTargetId] = useState('')
  const [busy, setBusy] = useState(false)
  const [pending, setPending] = useState(() => gameApi.pendingNarrativeCantrip(sessionId, characterId, userId))
  const [expanded, setExpanded] = useState(pending)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)

  useEffect(() => {
    let current = true
    gameApi.narrativeCantripView(sessionId, characterId)
      .then(value => { if (current) setView(value) })
      .catch(cause => { if (current) setError(cause.message || '暂时无法读取探索戏法。') })
    return () => { current = false }
  }, [sessionId, characterId, revision, combatRevision, refresh])

  if (!view?.spells?.length && !view?.observed_images?.length && !view?.observed_sounds?.length && !view?.dismissible_illusion_id
      && !view?.visible_appearances?.length && !view?.disguise_slots?.length && !view?.dismissible_disguise_id
      && !view?.dispel_slots?.length && !view?.cure_wounds_slots?.length && !view?.cure_wounds_disabled_reason
      && !view?.hideous_laughter_slots?.length && !view?.hideous_laughter_disabled_reason
      && (combatMode || !view?.concentration)
      && !pending && !result && (combatMode || !error)) return null

  const spell = combatMode ? undefined : view?.spells?.includes(chosen) ? chosen : view?.spells?.[0]
  const cleaning = spell === 'prestidigitation'
  const minorIllusion = spell === 'minor-illusion'
  const combined = minorIllusion && view?.improved_minor_illusion && illusionMode === 'combined'
  const mode = illusionMode === 'combined' ? (combined ? 'combined' : 'image') : illusionMode
  const image = minorIllusion && mode !== 'sound'
  const attachedSound = combined ? parseAccompanyingSound(attachedSoundDraft) : null
  const custom = minorIllusion && illusionPresentation === 'custom'
  const scheduled = minorIllusion && !image && illusionPresentation === 'scheduled'
  const soundSchedule = scheduled ? parseMinorIllusionSoundSchedule(illusionSoundDraft) : null
  const invalidDescription = (custom && !validMinorIllusionDescription(intent)) || (scheduled && !soundSchedule)
    || (combined && !attachedSound)
  const currentObject = view?.cleanable_objects?.some(item => item.id === objectId) ? objectId : ''
  const point = Object.fromEntries(axes.map(([axis]) => [axis, pointDraft[axis] ?? view?.board?.origin?.[axis] ?? 0]))
  const battle = view?.battle
  // Room presence can advance the session before the parent refreshes its snapshot.
  // Exploration posts the actor view's own world tick and revision for server validation.
  const staleView = !view || !Number.isInteger(revision)
    || (combatMode ? view.session_revision !== revision : view.session_revision < revision)
  const blocked = disabled || busy || pending || Boolean(view?.disabled_reason) || staleView
    || (combatMode && (!battle || battle.expected_combat_revision !== combatRevision))
  const concentration = combatMode ? null : view?.concentration
  const concentrationBlocked = disabled || busy || pending || staleView || Boolean(concentration?.disabled_reason)
  const actionBlocked = blocked || (combatMode && !battle?.action_available)
  const touchCostsAction = combatMode && battle?.touch_cost === 'action'
  const disguiseSlots = view?.disguise_slots || []
  const disguiseMetamagicOptions = view?.disguise_metamagic_options || []
  const activeMetamagic = disguiseMetamagicOptions.includes(disguiseMetamagic) ? disguiseMetamagic : ''
  const disguiseSlot = disguiseSlots.find(slot => slotKey(slot) === disguiseSlotKey) || disguiseSlots[0]
  const belongings = view?.disguise_item_options || []
  const disguiseAppearance = parseDisguiseAppearance(disguiseDraft, belongings)
  const dispelSlots = view?.dispel_slots || []
  const dispelTargets = view?.dispel_targets || []
  const dispelSlot = dispelSlots.find(slot => String(slot.level) === dispelSlotLevel) || dispelSlots[0]
  const dispelTarget = dispelTargets.some(target => target.id === dispelTargetId) ? dispelTargetId : ''
  const laughterSlots = combatMode ? [] : view?.hideous_laughter_slots || []
  const laughterSlot = laughterSlots.find(slot => slotKey(slot) === laughterSlotKey) || laughterSlots[0]
  const laughterTargets = view?.hideous_laughter_targets || []
  const laughterTarget = laughterTargets.some(target => target.id === laughterTargetId) ? laughterTargetId : ''
  const laughterError = !combatMode && view?.hideous_laughter_disabled_reason
  const healingSlots = combatMode ? [] : view?.cure_wounds_slots || []
  const healingSlot = healingSlots.find(slot => slotKey(slot) === healingSlotKey) || healingSlots[0]
  const distantHealingTargets = view?.cure_wounds_distant_targets
  const distantAvailable = Array.isArray(distantHealingTargets)
  const twinnedLevels = view?.cure_wounds_twinned_levels || []
  const useDistantHealing = healingMetamagic === 'distant'
  const useTwinnedHealing = healingMetamagic === 'twinned'
  const twinnedAvailable = twinnedLevels.includes(healingSlot?.level)
  const healingTargets = (useDistantHealing ? distantHealingTargets : view?.cure_wounds_targets) || []
  const healingTarget = healingTargets.some(target => target.id === healingTargetId) ? healingTargetId : ''
  const otherHealingTargets = useTwinnedHealing ? healingTargets.filter(target => target.id !== healingTarget) : []
  const secondHealingTarget = otherHealingTargets.some(target => target.id === secondHealingTargetId) ? secondHealingTargetId : ''
  const healingError = !combatMode && view?.cure_wounds_disabled_reason
  const healingMetamagicError = useTwinnedHealing && !twinnedAvailable ? '当前环级没有可用的孪生术法点。'
    : useDistantHealing && !distantAvailable ? '当前没有可用的远程术法点。' : ''
  const healingReady = !healingError && !healingMetamagicError && healingTarget
    && (!useTwinnedHealing || secondHealingTarget)
  const hasAppearance = Boolean(disguiseSlot || dispelSlot || healingSlot || healingError || laughterSlot || laughterError
    || concentration || view?.dismissible_disguise_id || view?.visible_appearances?.length)

  async function settle(recover, interaction) {
    setBusy(true)
    setError('')
    try {
      const command = interaction || {
        spell,
        ...(scheduled ? { sound_schedule: soundSchedule }
          : custom ? { illusion_description: intent.trim() } : { intent: intent.trim() }),
        ...(image ? { illusion_mode: 'image' } : {}),
        ...(attachedSound && { accompanying_sound: attachedSound }),
        ...(minorIllusion && !image && !scheduled && illusionVolume !== 'normal' && { sound_volume: illusionVolume }),
        ...(cleaning ? { object_id: currentObject } : {
          point: Object.fromEntries(axes.map(([axis]) => [axis, Number(point[axis])]))
        }),
      }
      const outcome = recover
        ? await gameApi.recoverNarrativeCantrip(sessionId, characterId, userId)
        : await gameApi.castNarrativeCantrip(sessionId, characterId, userId, {
          ...command, expected_session_revision: view.session_revision, expected_world_tick: view.world_tick,
          ...(combatMode && {
            battle: {
              combat_id: battle.combat_id, expected_turn_token: battle.expected_turn_token,
              expected_combat_revision: battle.expected_combat_revision,
            },
            ...(touchCostsAction && command.operation === 'touch' && command.illusion_id && { allow_action: true }),
          }),
        })
      setResult(outcome)
      await onChanged?.()
    } catch (cause) {
      setError(cause.message || '无法确认戏法结果。')
      if (cause.status === 409) {
        try {
          await onChanged?.()
        } catch { /* Retain the command error if the scene refresh also fails. */ }
      }
    } finally {
      setPending(gameApi.pendingNarrativeCantrip(sessionId, characterId, userId))
      setRefresh(value => value + 1)
      setBusy(false)
    }
  }

  return <details className="exploration-approach exploration-sleep" open={expanded}
    onToggle={event => setExpanded(event.currentTarget.open)}>
    <summary>{combatMode ? '战场物件 · 你的视角' : hasAppearance ? '探索施法与外观' : '探索戏法 · AI 主持'}</summary>
    <div className="approach-content">
      {spell && !custom && !scheduled && <p>AI 根据你的意图选择表现。施法、物品和计时由游戏规则结算。</p>}
      {error && <p role="alert">{error}</p>}
      {result && <p role="status">{result.narration}</p>}
      {pending && <button type="button" className="btn-gold" disabled={disabled || busy}
        onClick={() => settle(true)}>{combatMode ? '取回原互动结果' : '取回原施法结果'}</button>}
      {concentration && <div className="sleep-aim-actions">
        <span>正在专注 · {concentration.spell_name}</span>
        <button type="button" className="btn-ghost" disabled={concentrationBlocked}
          onClick={() => settle(false, { operation: 'end-concentration', concentration_ref: concentration.reference })}>
          结束专注
        </button>
        {concentration.disabled_reason && !pending && <span role="status">{concentration.disabled_reason}</span>}
      </div>}
      {view?.disabled_reason && !pending && <p role="status">{view.disabled_reason}</p>}
      {view?.active?.length > 0 && <ul aria-label="仍在生效的戏法">
        {view.active.map(effect => <li key={effect.spell}>
          {spells[effect.spell].label}{effect.illusion_mode === 'image' && ' · 图像'}，位置 ({effect.point.x}, {effect.point.y})，
          高 {effect.point.z} 尺，剩 {(effect.expires_at_tick - view.world_tick) * 6} 秒
        </li>)}
      </ul>}
      {view?.observed_images?.length > 0 && <ul aria-label="可见的场景物件">
        {view.observed_images.map(item => <li key={item.id}>
          <span>{item.object_name}，位置 ({item.point.x}, {item.point.y}){item.faint && ' · 微弱的幻象'}</span>
          {!item.faint && <div className="sleep-aim-actions">
            <button type="button" className="btn-ghost" disabled={actionBlocked}
              onClick={() => settle(false, { operation: 'examine', illusion_id: item.id })}>
              {combatMode ? '仔细查看（动作）' : '仔细查看'}</button>
            <button type="button" className="btn-ghost" disabled={blocked || !item.can_touch || (combatMode && !battle?.touch_cost)}
              onClick={() => settle(false, { operation: 'touch', illusion_id: item.id })}>
              {touchCostsAction ? '触摸（动作）' : '触摸'}</button>
          </div>}
        </li>)}
      </ul>}
      {view?.observed_sounds?.length > 0 && <ul aria-label="可听见的场景声响">
        {view.observed_sounds.map(item => <li key={item.id}>
          <span>{item.description}，位置 ({item.point.x}, {item.point.y})
            {item.sound_volume && ' · ' + minorIllusionSoundVolumes[item.sound_volume]}{item.faint && ' · 微弱的幻象'}</span>
          {!item.faint && <button type="button" className="btn-ghost" disabled={actionBlocked}
            onClick={() => settle(false, { operation: 'examine', illusion_id: item.id })}>
            {combatMode ? '仔细辨听（动作）' : '仔细辨听'}</button>}
        </li>)}
      </ul>}
      {view?.visible_appearances?.length > 0 && <ul aria-label="可见生物">
        {view.visible_appearances.map(person => <li key={person.subject_id}>
          <span>{person.name} · {person.description}{person.discerned && ' · 已识破易容'}</span>
          {!person.discerned && <div className="sleep-aim-actions">
            <button type="button" className="btn-ghost" disabled={actionBlocked}
              onClick={() => settle(false, { subject_id: person.subject_id, operation: 'examine' })}>
              {combatMode ? '仔细查看外观（动作）' : '仔细查看外观'}</button>
            <button type="button" className="btn-ghost" disabled={actionBlocked || !person.can_touch}
              onClick={() => settle(false, { subject_id: person.subject_id, operation: 'touch' })}>
              {combatMode ? '接触检查（动作）' : '接触检查'}</button>
          </div>}
          {person.items?.length > 0 && <div role="group" aria-label="随身物品">
            {person.items.map(item => <div key={item.key}>
              <span>{item.description}</span>
              {!person.discerned && <button type="button" className="btn-ghost"
                disabled={actionBlocked || !person.can_touch}
                onClick={() => settle(false, { subject_id: person.subject_id, operation: 'touch', item_key: item.key })}>
                {combatMode ? '接触物品（动作）' : '接触物品'}：{item.description}</button>}
            </div>)}
          </div>}
        </li>)}
      </ul>}
      {view?.dismissible_disguise_id && <button type="button" className="btn-ghost" disabled={actionBlocked}
        onClick={() => settle(false, { subject_id: characterId, operation: 'dismiss', effect_id: view.dismissible_disguise_id })}>
        {combatMode ? '解消易容术（动作）' : '解消易容术'}</button>}
      {dispelSlot && <form aria-label="消除魔法" onSubmit={event => {
        event.preventDefault()
        if (!blocked && dispelTarget) settle(false, {
          spell: 'dispel-magic', spell_level: dispelSlot.level, target_id: dispelTarget,
        })
      }}>
        <div className="sleep-aim-controls">
          <label>消除魔法环位
            <select value={dispelSlot.level} disabled={blocked} onChange={event => setDispelSlotLevel(event.target.value)}>
              {dispelSlots.map(slot => <option key={slot.level} value={slot.level}>
                {slot.level} 环法术位（剩 {slot.remaining}）
              </option>)}
            </select>
          </label>
          <label>消除魔法目标
            <select value={dispelTarget} disabled={blocked} onChange={event => setDispelTargetId(event.target.value)}>
              <option value="">选择生物</option>
              {dispelTargets.map(target => <option key={target.id} value={target.id}>{target.name}</option>)}
            </select>
          </label>
        </div>
        <div className="sleep-aim-actions">
          <button type="submit" className="btn-gold" disabled={blocked || !dispelTarget}>施放消除魔法</button>
        </div>
      </form>}
      {laughterError && <p role="status">塔莎狂笑术 · {laughterError}</p>}
      {laughterSlot && <form aria-label="塔莎狂笑术" onSubmit={event => {
        event.preventDefault()
        if (!blocked && !laughterError && laughterTarget) settle(false, {
          spell: 'hideous-laughter', spell_level: laughterSlot.level, target_id: laughterTarget, resource: laughterSlot.resource,
        })
      }}>
        <div className="sleep-aim-controls">
          <label>塔莎狂笑术资源
            <select value={slotKey(laughterSlot)} disabled={blocked} onChange={event => setLaughterSlotKey(event.target.value)}>
              {laughterSlots.map(slot => <option key={slotKey(slot)} value={slotKey(slot)}>
                {slot.resource === 'magic_initiate' ? '魔法学徒次数' : `${slot.level} 环法术位`}（剩 {slot.remaining}）
              </option>)}
            </select>
          </label>
          <label>塔莎狂笑术目标
            <select value={laughterTarget} disabled={blocked} onChange={event => setLaughterTargetId(event.target.value)}>
              <option value="">{laughterTargets.length ? '选择生物' : '30 尺内没有可选生物'}</option>
              {laughterTargets.map(target => <option key={target.id} value={target.id}>{target.name}</option>)}
            </select>
          </label>
        </div>
        <div className="sleep-aim-actions">
          <button type="submit" className="btn-gold" disabled={blocked || Boolean(laughterError) || !laughterTarget}>施放塔莎狂笑术</button>
        </div>
      </form>}
      {healingError && <p role="status">治愈创伤 · {healingError}</p>}
      {healingSlot && <form aria-label="治愈创伤" onSubmit={event => {
        event.preventDefault()
        if (!blocked && healingReady) settle(false, {
          spell: 'cure-wounds', spell_level: healingSlot.level, target_id: healingTarget, resource: healingSlot.resource,
          ...(healingMetamagic && { metamagic: healingMetamagic }),
          ...(useTwinnedHealing && { second_target_id: secondHealingTarget }),
        })
      }}>
        <div className="sleep-aim-controls">
          <label>治愈创伤资源
            <select value={slotKey(healingSlot)} disabled={blocked} onChange={event => setHealingSlotKey(event.target.value)}>
              {healingSlots.map(slot => <option key={slotKey(slot)} value={slotKey(slot)}>{spellResourceLabel(slot)}</option>)}
            </select>
          </label>
          {(distantAvailable || twinnedLevels.length > 0 || healingMetamagic) && <label>治愈创伤超魔
            <select value={healingMetamagic} disabled={blocked}
              onChange={event => setHealingMetamagic(event.target.value)}>
              <option value="">普通施法 · 触及</option>
              {(distantAvailable || useDistantHealing) && <option value="distant" disabled={!distantAvailable}>远程 · 1 点 · 30 尺</option>}
              {(twinnedLevels.length > 0 || useTwinnedHealing) && <option value="twinned" disabled={!twinnedAvailable}>
                {`孪生 · ${healingSlot.level} 点 · 两个触及目标`}
              </option>}
            </select>
          </label>}
          <label>治愈创伤目标
            <select value={healingTarget} disabled={blocked} onChange={event => setHealingTargetId(event.target.value)}>
              <option value="">{healingTargets.length ? '选择可治疗的生物' : '附近没有可治疗的生物'}</option>
              {healingTargets.map(target => <option key={target.id} value={target.id}>{target.name}</option>)}
            </select>
          </label>
          {useTwinnedHealing && <label>第二个治疗目标
            <select value={secondHealingTarget} disabled={blocked || !healingTarget}
              onChange={event => setSecondHealingTargetId(event.target.value)}>
              <option value="">{otherHealingTargets.length ? '选择另一名可触及生物' : '附近没有第二个可治疗的生物'}</option>
              {otherHealingTargets.map(target => <option key={target.id} value={target.id}>{target.name}</option>)}
            </select>
          </label>}
        </div>
        {healingMetamagicError && <p role="status">{healingMetamagicError}</p>}
        <div className="sleep-aim-actions">
          <button type="submit" className="btn-gold" disabled={blocked || !healingReady}>施放治愈创伤</button>
        </div>
      </form>}
      {disguiseSlot && <form aria-label="易容术" onSubmit={event => {
        event.preventDefault()
        if (!blocked && disguiseAppearance) settle(false, { spell: 'disguise-self', spell_level: disguiseSlot.level,
          resource: disguiseSlot.resource, intent: disguiseDraft.outfit === 'ai' ? disguiseIntent.trim() : '',
          appearance: disguiseAppearance, ...(activeMetamagic && { metamagic: activeMetamagic }) })
      }}>
        <div className="sleep-aim-controls">
          <label>易容术资源
            <select value={slotKey(disguiseSlot)} disabled={blocked} onChange={event => setDisguiseSlotKey(event.target.value)}>
              {disguiseSlots.map(slot => <option key={slotKey(slot)} value={slotKey(slot)}>
                {spellResourceLabel(slot)}
              </option>)}
            </select>
          </label>
          {disguiseMetamagicOptions.length > 0 && <label>易容术超魔
            <select value={activeMetamagic} disabled={blocked} onChange={event => setDisguiseMetamagic(event.target.value)}>
              <option value="">普通施法</option>
              {disguiseMetamagicOptions.includes('extended') && <option value="extended">延时法术 · 1 点 · 持续两小时</option>}
              {disguiseMetamagicOptions.includes('subtle') && <option value="subtle">精妙法术 · 1 点 · 免言语和姿势</option>}
            </select>
          </label>}
          <DisguiseAppearanceFields draft={disguiseDraft} onChange={setDisguiseDraft} disabled={blocked} items={belongings} allowModel />
        </div>
        <div className="sleep-aim-actions">
          {disguiseDraft.outfit === 'ai' && <label>装束意图（可选）
            <input value={disguiseIntent} maxLength={200} disabled={blocked}
              onChange={event => setDisguiseIntent(event.target.value)} />
          </label>}
          <button type="submit" className="btn-gold" title={disguiseAppearanceError(disguiseDraft, belongings)}
            disabled={blocked || !disguiseAppearance}>施放易容术</button>
        </div>
      </form>}
      {view?.dismissible_illusion_id && <button type="button" className="btn-ghost" disabled={actionBlocked}
        onClick={() => settle(false, { operation: 'dismiss', illusion_id: view.dismissible_illusion_id })}>
        {combatMode ? '解消次级幻象（动作）' : '解消次级幻象'}</button>}
      {spell && view?.board && <form onSubmit={event => {
        event.preventDefault()
        if (!blocked && !invalidDescription && (!cleaning || currentObject)) settle(false)
      }}>
        <div className="sleep-aim-actions">
          <label>探索戏法
            <select value={spell} disabled={blocked} onChange={event => {
              setChosen(event.target.value)
              setIllusionPresentation('model')
              setIntent('')
            }}>
              {view.spells.map(id => <option key={id} value={id}>{spells[id].label} · {spells[id].effect}</option>)}
            </select>
          </label>
          {minorIllusion && <label>幻象形式
            <select value={mode} disabled={blocked} onChange={event => {
              setIllusionMode(event.target.value)
              if (event.target.value !== 'sound' && scheduled) setIllusionPresentation('model')
              setIntent('')
            }}>
              <option value="sound">声响</option>
              <option value="image">物体图像</option>
              {view.improved_minor_illusion && <option value="combined">物体图像与声响</option>}
            </select>
          </label>}
          {minorIllusion && <label>幻象表现
            <select value={illusionPresentation} disabled={blocked} onChange={event => {
              setIllusionPresentation(event.target.value)
              setIntent('')
            }}>
              <option value="model">AI 选择</option>
              <option value="custom">自定义表现</option>
              {!image && <option value="scheduled">分段发声</option>}
            </select>
          </label>}
          {minorIllusion && !image && !scheduled && <IllusionSoundVolumeField value={illusionVolume}
            onChange={setIllusionVolume} disabled={blocked} />}
          {cleaning && <label>清洁物件
            <select value={currentObject} required disabled={blocked} onChange={event => setObjectId(event.target.value)}>
              <option value="">{view.cleanable_objects.length ? '选择物件' : '附近无可清洁的物件'}</option>
              {view.cleanable_objects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>}
        </div>
        {!cleaning && <div className="sleep-aim-controls">
          {axes.map(([axis, label]) => <label key={axis}>{label}
            <input type="number" min={0} required step={axis === 'z' ? 'any' : 1}
              max={axis === 'x' ? view.board.width - 1 : axis === 'y' ? view.board.height - 1 : 10000}
              value={point[axis]} disabled={blocked}
              onChange={event => setPointDraft(previous => ({ ...previous, [axis]: event.target.value }))} />
          </label>)}
        </div>}
        {combined && <IllusionAccompanyingSoundFields draft={attachedSoundDraft}
          onChange={setAttachedSoundDraft} disabled={blocked} />}
        {scheduled && <IllusionSoundScheduleFields draft={illusionSoundDraft} onChange={setIllusionSoundDraft} disabled={blocked} />}
        <div className="sleep-aim-actions">
          {!scheduled && <label>{custom ? (image ? '五尺立方内的物体描述' : '声响描述') : '表现意图（可选）'}
            <input value={intent} maxLength={minorIllusionDescriptionLimit} required={custom}
              placeholder={image ? '例如一个木箱' : spells[spell].prompt} disabled={blocked}
              onChange={event => setIntent(event.target.value)} />
          </label>}
          <button type="submit" className="btn-gold" disabled={blocked || invalidDescription || (cleaning && !currentObject)}>施放戏法</button>
        </div>
      </form>}
    </div>
  </details>
}
