import SpellRayPicker from './SpellRayPicker'
import FireBoltTargetPicker from './FireBoltTargetPicker'
import BlightPlantTargetPicker from './BlightPlantTargetPicker'
import { isBlight } from '../../utils/blightPlants'
import { isFireBolt } from '../../utils/fireBolt'
import SpellMissilePicker from './SpellMissilePicker'
import { spellMissileCount, spellMissileTargets, spellMissileDisabledReason } from '../../utils/spellMissiles'
import { chromaticOrbElements, isChromaticOrb, chromaticOrbChoiceError } from '../../utils/chromaticOrb'
import {
  availableSorceryPoints, knownMetamagic, metamagicCosts, metamagicPointCost,
  supportsDistantSpell, supportsTwinnedSpell, withMetamagicRange,
} from '../../utils/metamagic'
import BanishmentTargetPicker from './BanishmentTargetPicker'
import AcidSplashTargetPicker from './AcidSplashTargetPicker'
import { isAcidSplash, acidSplashTargetError } from '../../utils/acidSplash'
import { isBanishment, banishmentTargetError } from '../../utils/banishment'
import { spellRayCount, spellRayTargets, spellRayDisabledReason } from '../../utils/spellRays'
/**
 * SpellModal — 战斗中的法术选择弹窗。
 *
 * 原内嵌在 pages/Combat.jsx，抽出来独立组件化。
 * 无 business state，只接受 props 并通过 onCast / onClose 回调外抛。
 *
 * Props:
 *   spells       - Array<{name, level, type, damage, heal, desc, aoe}>
 *   cantrips     - string[] 已知戏法名字
 *   slots        - { "1st": 2, "2nd": 1, ... } 当前法术位余量
 *   onCast       - (spell, level: number) => void
 *   onClose      - () => void
 *   onSpellHover - (spell|null, lockedCenter?) => void  可选，用于地图范围预览
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { gameApi } from '../../api/client'
import { SpellIcon } from '../Icons'
import SpellModalTabs from './SpellModalTabs'
import SpellModalList from './SpellModalList'
import SpellModalActions from './SpellModalActions'
import ReadySpellControl from './ReadySpellControl'
import SpellCastPlan from './SpellCastPlan'
import SpellPointPicker from './SpellPointPicker'
import SlowCubePlacementFields from './SlowCubePlacementFields'
import { hasIceStormCylinder, previewIceStormShape } from '../../utils/iceStorm'
import {
  collectSpellCastTargetIds,
  sphereAim,
  fireballSpreadRule,
  getMagicInitiateSpellCastInfo,
  getSpellCastDisabledReason,
  slowCubeAim,
  slowTargetError,
  spellNameMatches,
  twinnedCureWoundsTargetError,
} from '../../utils/combat'
import { buildSpellCastPlan } from '../../utils/spellCastPlan'
import { getBardicInspiration } from '../../utils/bardicInspiration'
import {
  initialAccompanyingSoundDraft, initialMinorIllusionSoundDraft, minorIllusionDescriptionLimit,
  minorIllusionOptions, minorIllusionPlacementError, parseAccompanyingSound, parseMinorIllusionSoundSchedule,
} from '../../utils/minorIllusion'
import IllusionSoundScheduleFields, { IllusionAccompanyingSoundFields, IllusionSoundVolumeField } from '../IllusionSoundScheduleFields'
import DisguiseAppearanceFields from '../DisguiseAppearanceFields'
import { ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT, ARTIFICER_INITIATE_USES } from '../../utils/artificerInitiate'
import { defaultDisguiseDraft, disguiseAppearanceError, hasMaskOfManyFaces, MASK_OF_MANY_FACES, parseDisguiseAppearance } from '../../utils/disguise'

function isCantripSpell(spell, cantripNames) {
  return spell.level === 0 || (cantripNames || []).some(name => spellNameMatches(spell, name))
}

import { requiresSpellConsent } from '../../utils/spellConsent'
import SpellConsentRequest from './SpellConsentRequest'

export default function SpellModal({
  sessionId,
  spells = [],
  identityIssues = [],
  cantrips = [],
  slots = {},
  quickPick,
  selectedTarget = null,
  playerId = null,
  combat = null,
  aoeHover = null,
  aoeLockedCenter = null,
  onCast,
  onReady,
  readyDisabled = false,
  onClose,
  onSpellHover,
  onResetAoeCenter,
  useBardicSpellSave = false,
  onToggleBardicSpellSave,
  consentCommand,
}) {
  const [selectedSpell, setSelectedSpell] = useState(null)
  const appliedQuickPick = useRef(null)
  const [level, setLevel] = useState(0)  // 0 = 戏法标签页
  const [pointChoice, setPointChoice] = useState(null)
  const [metaChoice, setMetaChoice] = useState(null)
  const [twinnedChoice, setTwinnedChoice] = useState(null)
  const [rayChoice, setRayChoice] = useState(null)
  const [missileChoice, setMissileChoice] = useState(null)
  const [rayMode, setRayMode] = useState('sequential')
  const [banishChoice, setBanishChoice] = useState(null)
  const [acidChoice, setAcidChoice] = useState(null)
  const [slowPlacement, setSlowPlacement] = useState({ face: 'bottom', height: '0', includeOrigin: false })
  const [slowChoice, setSlowChoice] = useState(null)
  const slow = spellNameMatches(selectedSpell, 'Slow')
  const [orbChoice, setOrbChoice] = useState(null)
  const [fireBoltChoice, setFireBoltChoice] = useState(null)
  const [plantChoice, setPlantChoice] = useState(null)
  const [originChoice, setOriginChoice] = useState(null)
  const [faceOffsetChoice, setFaceOffsetChoice] = useState(null)
  const [iceStormOriginChoice, setIceStormOriginChoice] = useState(null)
  const [illusionMode, setIllusionMode] = useState('image')
  const [illusionOption, setIllusionOption] = useState('chest')
  const [illusionDescription, setIllusionDescription] = useState('')
  const [illusionSoundDraft, setIllusionSoundDraft] = useState(initialMinorIllusionSoundDraft)
  const [illusionVolume, setIllusionVolume] = useState('normal')
  const [attachedSoundDraft, setAttachedSoundDraft] = useState(initialAccompanyingSoundDraft)
  const [illusionDraft, setIllusionDraft] = useState({})
  const [disguiseDraft, setDisguiseDraft] = useState(defaultDisguiseDraft)
  const [disguiseViewResult, setDisguiseViewResult] = useState(null)
  const [disguiseRefresh, setDisguiseRefresh] = useState(0)
  const [disguiseResource, setDisguiseResource] = useState(null)
  const [initiatePayment, setInitiatePayment] = useState(null)
  const caster = (playerId ? combat?.entities?.[playerId] : combat?.player) || null
  const illusion = spellNameMatches(selectedSpell, 'Minor Illusion')
  const improvedIllusion = caster?.improved_minor_illusion === true
  const combined = improvedIllusion && illusionMode === 'combined'
  const baseIllusionMode = illusionMode === 'combined' ? 'image' : illusionMode
  const attachedSound = combined ? parseAccompanyingSound(attachedSoundDraft) : null
  const disguise = spellNameMatches(selectedSpell, 'Disguise Self')
  const disguiseScope = disguise && sessionId && playerId
    ? JSON.stringify([sessionId, playerId, combat?.id ?? combat?.combat_id]) : null
  const disguiseViewKey = disguiseScope && JSON.stringify([
    disguiseScope, combat?.session_revision, combat?.combat_revision, disguiseRefresh,
  ])
  const disguiseView = disguiseViewKey && disguiseViewResult?.key === disguiseViewKey ? disguiseViewResult : null
  const belongings = disguiseView?.items || []
  useEffect(() => {
    if (!disguiseViewKey) return
    let current = true
    gameApi.narrativeCantripView(sessionId, playerId)
      .then(view => {
        if (current) setDisguiseViewResult({ key: disguiseViewKey, items: view.disguise_item_options || [],
          slots: Array.isArray(view.combat_disguise_slots) ? view.combat_disguise_slots : null })
      })
      .catch(() => { if (current) setDisguiseViewResult({ key: disguiseViewKey, items: [], slots: null }) })
    return () => { current = false }
  }, [disguiseViewKey, sessionId, playerId])
  const illusionOrigin = combat?.entity_positions?.[playerId]
  const illusionAxes = [['x', '横格', 19], ['y', '纵格', 11], ['z', '高度（尺）', 10000]]
  const illusionPoint = Object.fromEntries(illusionAxes.map(([axis]) => [axis, illusionDraft[axis] ?? illusionOrigin?.[axis] ?? 0]))
  const illusionPlacement = illusion && (!combined || attachedSound) ? {
    mode: baseIllusionMode, option_id: illusionOption,
    ...(attachedSound && { accompanying_sound: attachedSound }),
    ...(illusionOption === 'custom' && { illusion_description: illusionDescription.trim() }),
    ...(illusionOption === 'scheduled' && { sound_schedule: parseMinorIllusionSoundSchedule(illusionSoundDraft) }),
    ...(illusionMode === 'sound' && illusionOption !== 'scheduled' && illusionVolume !== 'normal' && { sound_volume: illusionVolume }),
    point: Object.fromEntries(Object.entries(illusionPoint).map(([axis, value]) => [axis, value === '' ? NaN : Number(value)])) } : null
  const burningHands = spellNameMatches(selectedSpell, 'Burning Hands')
  const colorSpray = spellNameMatches(selectedSpell, 'Color Spray')
  const thunderwave = spellNameMatches(selectedSpell, 'Thunderwave')
  const lightningBolt = spellNameMatches(selectedSpell, 'Lightning Bolt')
  const iceStorm = hasIceStormCylinder(selectedSpell)
  const directionalOrigin = burningHands || thunderwave || lightningBolt || colorSpray
  const includeOrigin = directionalOrigin && originChoice?.spell === selectedSpell?.name && originChoice.include === true
  const faceOffsetText = faceOffsetChoice && faceOffsetChoice.spell === selectedSpell?.name ? faceOffsetChoice.value : '0'
  const faceOffsetFt = faceOffsetText.trim() === '' ? NaN : Number(faceOffsetText)
  const fireBolt = isFireBolt(selectedSpell)
  const fireBoltObjectId = fireBolt && fireBoltChoice?.spell === selectedSpell?.name ? fireBoltChoice.id : ''
  const blight = isBlight(selectedSpell)
  const plantId = blight && plantChoice?.spell === selectedSpell?.name ? plantChoice.id : ''
  const orb = isChromaticOrb(selectedSpell)
  const orbDamageType = orbChoice && orbChoice.spell === selectedSpell?.name ? orbChoice.value : ''
  const orbError = chromaticOrbChoiceError(selectedSpell, orb ? orbDamageType : null)
  const acidSplash = isAcidSplash(selectedSpell)
  const acidKey = `${selectedSpell?.name}:${level}`
  const acidIds = useMemo(() => acidChoice?.key === acidKey ? acidChoice.ids : selectedTarget ? [selectedTarget] : [],
    [acidChoice, acidKey, selectedTarget])
  const banishing = isBanishment(selectedSpell)
  const banishKey = `${selectedSpell?.name}:${level}`
  const banishIds = useMemo(() => banishChoice?.key === banishKey ? banishChoice.ids : selectedTarget ? [selectedTarget] : [],
    [banishChoice, banishKey, selectedTarget])
  const primaryTarget = illusion ? null : disguise ? playerId
    : plantId || fireBoltObjectId || (banishing ? banishIds[0] || null : acidSplash ? acidIds[0] || null : selectedTarget)
  const rayCount = spellRayCount(selectedSpell, level)
  const missileCount = spellMissileCount(selectedSpell, level)
  const missileKey = `${selectedSpell?.name}:${level}`
  const missileTargets = spellMissileTargets(selectedSpell, level,
    missileChoice?.key === missileKey ? missileChoice.targets : null, selectedTarget)
  const rayKey = `${selectedSpell?.name}:${level}`
  const rayTargets = spellRayTargets(selectedSpell, level, rayChoice?.key === rayKey ? rayChoice.targets : null, selectedTarget)
  const submittedRayTargets = rayMode === 'sequential' ? rayTargets.slice(0, 1) : rayTargets
  const metamagic = metaChoice?.spell === selectedSpell?.name ? (metaChoice?.value || '') : ''
  const effectiveSpell = useMemo(() => !selectedSpell ? selectedSpell : {
    ...withMetamagicRange(selectedSpell, metamagic), ...(metamagic === 'quickened' ? { casting_time: 'bonus_action' } : {}),
    ...(directionalOrigin ? { area_include_origin: includeOrigin } : {}),
    ...(thunderwave ? { area_face_offset_ft: faceOffsetFt } : {}),
    ...(slow ? { area_include_origin: slowPlacement.includeOrigin } : {}),
  }, [selectedSpell, metamagic, directionalOrigin, thunderwave, includeOrigin, faceOffsetFt, slow, slowPlacement.includeOrigin])
  const teleport = Boolean(selectedSpell?.teleport_range)
  const needsPoint = teleport || Boolean(selectedSpell?.aoe || selectedSpell?.hp_pool_dice)
  const selectedPoint = pointChoice && pointChoice.spell === selectedSpell?.name ? pointChoice.key : null
  const candidateFireball = Boolean(fireballSpreadRule(selectedSpell))
  const confusion = spellNameMatches(selectedSpell, 'Confusion')
  const sleep = spellNameMatches(selectedSpell, 'Sleep')
  const sphere = confusion || sleep
  const [sphereHeight, setSphereHeight] = useState('0')
  const usesLockedPreview = candidateFireball || iceStorm || sphere || slow
  const lockedCenter = selectedPoint || aoeLockedCenter || null
  const planarAoe = candidateFireball ? lockedCenter
    : iceStorm || sphere || slow ? (lockedCenter || aoeHover)
    : needsPoint ? (selectedPoint || aoeHover) : aoeHover
  const iceStormTop = iceStorm && iceStormOriginChoice === selectedSpell?.name
  const slowAim = slow ? slowCubeAim(lockedCenter || planarAoe, slowPlacement) : null
  const slowOptions = useMemo(() => slow && slowAim ? collectSpellCastTargetIds({
    spell: effectiveSpell, playerId, combat, aoeHover: slowAim, ignoreTargetCap: true,
  }) : [], [slow, slowAim, effectiveSpell, playerId, combat])
  const slowIds = useMemo(() => slowChoice?.aim === slowAim
    ? slowChoice.ids.filter(id => slowOptions.includes(id)) : [], [slowChoice, slowAim, slowOptions])
  const effectiveAoe = slow ? slowAim : iceStormTop && planarAoe ? `${planarAoe}_40`
    : sphere ? sphereAim(planarAoe, sphereHeight) : planarAoe
  const iceStormShape = iceStorm ? previewIceStormShape(effectiveAoe, combat?.entity_positions?.[playerId], combat?.grid_data) : null
  const shatter = spellNameMatches(selectedSpell, 'Shatter')
  const fireball = spellNameMatches(selectedSpell, 'Fireball')

  const slotLabel = (lvl) => ['1st','2nd','3rd','4th','5th','6th','7th','8th','9th'][lvl-1] || `${lvl}th`
  const slotAvailable = (lvl) => slots?.[slotLabel(lvl)] || 0
  const magicInitiateAvailable = (lvl) => spells.some(spell =>
    getMagicInitiateSpellCastInfo({ spell, character: caster, castLevel: lvl }).canUse)
  const mask = hasMaskOfManyFaces(caster)
  const initiate = caster?.class_resources?.[ARTIFICER_INITIATE_USES] === 1
    && spells.some(spell => spellNameMatches(spell, 'Disguise Self'))
  const actionOffer = caster?.derived?.artificer_initiate_casting
  const initiateAction = Boolean(actionOffer?.spell && spellNameMatches(selectedSpell, actionOffer.spell))
  const actionResources = (actionOffer?.options || []).filter(option => option.level === level)
  const actionScope = JSON.stringify([playerId, actionOffer?.spell, level])
  const remembered = initiatePayment?.scope === actionScope ? initiatePayment.resource : null
  const chosenActionResource = remembered
    ? actionResources.find(option => option.resource === remembered) : actionResources[0]
  const explicitInitiate = [ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT].includes(chosenActionResource?.resource)
  const tabAvailable = (lvl) => slotAvailable(lvl) + (magicInitiateAvailable(lvl) ? 1 : 0)
    + (mask && lvl === 1 ? 1 : 0) + (initiate && lvl === 1 ? 1 : 0)
    + Number((actionOffer?.options || []).some(option => option.level === lvl && option.resource === ARTIFICER_INITIATE_FREE))
  const disguiseAppearance = disguise ? parseDisguiseAppearance(disguiseDraft, belongings) : null
  const disguiseResources = (disguiseView?.slots || []).filter(option => option.level === level)
  const disguiseChoiceScope = JSON.stringify([disguiseScope, level])
  const preferredDisguiseResource = disguiseResource?.scope === disguiseChoiceScope ? disguiseResource.resource : null
  const chosenDisguiseResource = preferredDisguiseResource
    ? disguiseResources.find(option => option.resource === preferredDisguiseResource) : disguiseResources[0]
  const disguisePayment = disguiseAppearance && chosenDisguiseResource
    ? { appearance: disguiseAppearance, resource: chosenDisguiseResource.resource } : null
  const disguiseResourceError = !disguise ? ''
    : !disguiseViewKey || disguiseView?.slots === null ? '无法确认易容术资源'
    : !disguiseView ? '正在核对易容术资源'
    : disguiseResources.length === 0 ? '当前环级没有可用的易容术资源'
    : !chosenDisguiseResource ? '原易容术资源已不可用，请重新选择' : ''
  const selectedAvailable = (lvl) => disguise ? Number(Boolean(chosenDisguiseResource))
    : initiateAction ? Number(Boolean(chosenActionResource)) : slotAvailable(lvl) + (
    getMagicInitiateSpellCastInfo({ spell: selectedSpell, character: caster, castLevel: lvl }).canUse ? 1 : 0
  )

  const cantripList = spells.filter(spell => isCantripSpell(spell, cantrips))
  const spellList   = spells.filter(s => s.level > 0 && !isCantripSpell(s, cantrips))
  const shownSpells = level === 0 ? cantripList : spellList.filter(s => s.level <= level)

  useEffect(() => {
    if (!quickPick) { appliedQuickPick.current = null; return }
    if (appliedQuickPick.current === quickPick) return
    const picked = spells.find(spell => spellNameMatches(spell, quickPick))
    if (!picked) return
    appliedQuickPick.current = quickPick
    setSelectedSpell(picked)
    setLevel(isCantripSpell(picked, cantrips) ? 0 : picked.level)
    onSpellHover?.(picked)
  }, [cantrips, onSpellHover, quickPick, spells])

  const isSorcerer = ['Sorcerer', '术士'].includes(caster?.char_class) && caster?.level >= 3
  const learnedMetamagic = knownMetamagic(caster)
  const sorceryPoints = availableSorceryPoints(caster)
  const metamagicCost = metamagicPointCost(metamagic, level)
  const castOptions = { spell: effectiveSpell, level, available: selectedAvailable, playerId, combat, metamagic,
    spellResource: explicitInitiate ? chosenActionResource.resource : null }
  const twinned = metamagic === 'twinned'
  const pairedTargets = useMemo(() => {
    if (!twinned) return []
    const chosen = twinnedChoice?.spell === selectedSpell?.name ? twinnedChoice : null
    return [chosen?.first ?? primaryTarget ?? playerId ?? '', chosen?.second ?? '']
  }, [twinned, twinnedChoice, selectedSpell?.name, primaryTarget, playerId])
  const twinnedCandidates = twinned ? Object.entries(combat?.entities || {}).filter(([id]) =>
    combat.entity_positions?.[id] && !getSpellCastDisabledReason({ ...castOptions, selectedTarget: id })) : []
  const twinError = twinned ? twinnedCureWoundsTargetError(castOptions, pairedTargets) : ''
  const selectionUnavailable = Boolean(selectedSpell && !spells.some(spell => spell.name === selectedSpell.name))
    || Boolean(metamagic && !learnedMetamagic.includes(metamagic))
  const castDisabledReason = (selectionUnavailable ? '该法术已不在当前角色的可用列表中，请重新选择。' : '') || (acidSplash ? acidSplashTargetError({ ids: acidIds, playerId, combat }) : '') || (banishing ? banishmentTargetError({ ids: banishIds, level, playerId, combat }) : '') || (metamagicCost > sorceryPoints ? '术法点不足' : '') || (twinned ? twinError : rayCount ? spellRayDisabledReason(castOptions, submittedRayTargets) : getSpellCastDisabledReason({
    ...castOptions,
    cantrips,
    selectedTarget: primaryTarget,
    aoeHover: effectiveAoe,
    destination: teleport ? selectedPoint : null,
  }))
  const missileError = missileCount ? spellMissileDisabledReason(castOptions, missileTargets) : ''
  const slowError = slow ? slowTargetError({ spell: effectiveSpell, ids: slowIds, playerId, combat,
    aoeHover: lockedCenter ? slowAim : null }) : ''
  const illusionError = illusion
    ? combined && !attachedSound ? '请填写有效的伴随声响' : minorIllusionPlacementError(illusionPlacement, illusionOrigin)
    : ''
  const disguiseError = disguise ? disguiseAppearanceError(disguiseDraft, belongings) : ''
  const initiateError = initiateAction && !chosenActionResource ? '请选择当前环级可用的施法资源' : ''
  const effectiveCastDisabledReason = initiateError || disguiseResourceError || disguiseError || illusionError || orbError || slowError || (missileCount
    ? (selectionUnavailable ? '该法术已不在当前角色的可用列表中，请重新选择。' : '') || (metamagicCost > sorceryPoints ? '术法点不足' : '') || missileError
    : castDisabledReason)
  const canCast = !effectiveCastDisabledReason
  const selectedTargetEntity = primaryTarget ? combat?.entities?.[primaryTarget] : null
  const selectedTargetBardic = getBardicInspiration(selectedTargetEntity)
  const showBardicSpellSave = Boolean(selectedSpell?.save && selectedTargetBardic
    && !spellNameMatches(selectedSpell, 'Hideous Laughter'))
  const castPlan = useMemo(() => buildSpellCastPlan({
    spell: effectiveSpell,
    level,
    cantrips,
    slots,
    selectedTarget: primaryTarget,
    selectedTargetIds: twinned ? pairedTargets.filter(Boolean) : slow ? slowIds : banishing ? banishIds : acidSplash ? acidIds : [],
    metamagic,
    playerId,
    combat,
    aoeHover: effectiveAoe,
    destination: teleport ? selectedPoint : null,
    aoeLockedCenter: selectedPoint ? effectiveAoe : aoeLockedCenter,
    disguiseResource: disguise ? chosenDisguiseResource ?? null : undefined,
    actionResource: initiateAction ? chosenActionResource ?? null : undefined,
    disabledReason: effectiveCastDisabledReason,
  }), [effectiveAoe, aoeLockedCenter, cantrips, effectiveCastDisabledReason, combat, level, playerId, effectiveSpell, primaryTarget, slots, teleport, selectedPoint, banishing, banishIds, acidSplash, acidIds, slow, slowIds, disguise, chosenDisguiseResource, initiateAction, chosenActionResource, twinned, pairedTargets, metamagic])
  const castPlanId = 'spell-modal-cast-plan'
  const showConsent = requiresSpellConsent(selectedSpell)
    && selectedSpell.support?.combat_mode !== 'unavailable'

  const previewLockedPoint = (center, top = iceStormTop) => {
    const preview = iceStorm ? { ...effectiveSpell, ice_storm_origin_height: top ? 40 : 0 } : effectiveSpell
    if (sphere) onSpellHover?.(preview, sphereAim(center, sphereHeight), level)
    else if (slow) onSpellHover?.(preview, slowCubeAim(center, slowPlacement), level)
    else onSpellHover?.(preview, center)
  }
  const updateSlowPlacement = placement => {
    setSlowPlacement(placement)
    if (lockedCenter) onSpellHover?.({ ...effectiveSpell, area_include_origin: placement.includeOrigin }, slowCubeAim(lockedCenter, placement), level)
  }
  const selectSpell = spell => {
    if (usesLockedPreview && lockedCenter && spell?.name !== selectedSpell.name) {
      setPointChoice(null)
      if (slow) setSlowChoice(null)
      onSpellHover?.(null)
    }
    setSelectedSpell(spell)
  }

  return (
    <div className="spell-modal-backdrop" onClick={onClose}>
      <section
        onClick={e => e.stopPropagation()}
        className="panel spell-modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="spell-modal-title"
        aria-describedby={castPlanId}
      >
        <div className="spell-modal-head">
          <h2 id="spell-modal-title" className="spell-modal-title">
            <SpellIcon size={14} color="#8a5af6" className="spell-modal-title-icon" />
            选择法术
          </h2>
          <button
            type="button"
            className="spell-modal-close"
            aria-label="关闭施法面板"
            onClick={onClose}
          >
            ×
          </button>
        </div>

        {identityIssues.length > 0 && <p role="alert" className="spell-identity-notice">{identityIssues.join(' ')}</p>}
        <SpellModalTabs
          level={level}
          setLevel={setLevel}
          setSelectedSpell={selectSpell}
          cantripCount={cantripList.length}
          spellList={spellList}
          available={tabAvailable}
        />

        <SpellModalList
          level={level}
          shownSpells={shownSpells}
          cantrips={cantrips}
          caster={caster}
          combat={combat}
          playerId={playerId}
          selectedTarget={selectedTarget}
          fireBoltObjectId={fireBoltObjectId}
          blightPlantId={plantId}
          selectedSpell={selectedSpell}
          metamagic={metamagic}
          setSelectedSpell={selectSpell}
          onSpellHover={usesLockedPreview && lockedCenter ? undefined : spell => {
            if (spellNameMatches(spell, 'Confusion') || spellNameMatches(spell, 'Sleep')) onSpellHover?.(spell, null, level)
            else onSpellHover?.(spell)
          }}
        />

        {fireBolt && <FireBoltTargetPicker combat={combat} creatureId={selectedTarget} objectId={fireBoltObjectId}
          onChange={id => setFireBoltChoice({ spell: selectedSpell.name, id })} />}
        {blight && <BlightPlantTargetPicker combat={combat} creatureId={selectedTarget} plantId={plantId}
          onChange={id => setPlantChoice({ spell: selectedSpell.name, id })} />}
        {disguise && <div className="spell-metamagic">
          {disguiseResources.length > 0 && <label>易容术资源
            <select value={chosenDisguiseResource?.resource || ''}
              onChange={event => setDisguiseResource({ scope: disguiseChoiceScope, resource: event.target.value })}>
              {!chosenDisguiseResource && <option value="" disabled>请选择可用资源</option>}
              {disguiseResources.map(({ resource }) => <option key={resource} value={resource}>
                {resource === MASK_OF_MANY_FACES ? '万面大师 · 随意施法'
                  : resource === 'magic_initiate' ? '魔法学徒'
                  : resource === ARTIFICER_INITIATE_FREE ? '奇械师入门 · 免费施法'
                  : resource === ARTIFICER_INITIATE_SLOT ? `奇械师入门 · ${level} 环法术位` : `${level} 环法术位`}
              </option>)}
            </select>
          </label>}
          {disguiseView?.slots === null && <button type="button" className="btn-fantasy"
            onClick={() => setDisguiseRefresh(value => value + 1)}>重试读取易容术资源</button>}
          <DisguiseAppearanceFields draft={disguiseDraft} onChange={setDisguiseDraft} items={belongings} />
        </div>}
        {illusion && <div className="spell-metamagic">
          <label>幻象形式
            <select value={combined ? 'combined' : baseIllusionMode} onChange={event => {
              const mode = event.target.value
              setIllusionMode(mode)
              setIllusionOption(Object.keys(minorIllusionOptions[mode === 'combined' ? 'image' : mode])[0])
              setIllusionDescription('')
            }}>
              <option value="image">物体图像</option>
              <option value="sound">声响</option>
              {improvedIllusion && <option value="combined">物体图像与声响</option>}
            </select>
          </label>
          <label>幻象表现
            <select value={illusionOption} onChange={event => setIllusionOption(event.target.value)}>
              {Object.entries(minorIllusionOptions[baseIllusionMode]).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
              <option value="custom">自定义表现</option>
              {illusionMode === 'sound' && <option value="scheduled">分段发声</option>}
            </select>
          </label>
          {illusionOption === 'custom' && <label>{baseIllusionMode === 'image' ? '五尺立方内的物体描述' : '声响描述'}
            <input value={illusionDescription} maxLength={minorIllusionDescriptionLimit}
              onChange={event => setIllusionDescription(event.target.value)} />
          </label>}
          {illusionMode === 'sound' && illusionOption !== 'scheduled' && <IllusionSoundVolumeField
            value={illusionVolume} onChange={setIllusionVolume} />}
          {illusionOption === 'scheduled' && <IllusionSoundScheduleFields draft={illusionSoundDraft}
            onChange={setIllusionSoundDraft} />}
          {combined && <IllusionAccompanyingSoundFields draft={attachedSoundDraft} onChange={setAttachedSoundDraft} />}
          {illusionAxes.map(([axis, label, max]) => <label key={axis}>{label}
            <input type="number" min={0} max={max} step={axis === 'z' ? 'any' : 1} value={illusionPoint[axis]}
              onChange={event => setIllusionDraft({ ...illusionDraft, [axis]: event.target.value })} />
          </label>)}
        </div>}
        {orb && <div className="spell-metamagic">
          <label>繁彩球伤害类型
            <select aria-label="繁彩球伤害类型" value={orbDamageType}
              onChange={event => setOrbChoice({ spell: selectedSpell.name, value: event.target.value })}>
              <option value="">请选择一种元素</option>
              {chromaticOrbElements.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <small>本次施法只使用所选元素；准备时固定所选元素，释放和恢复时保持。</small>
        </div>}
        {isSorcerer && selectedSpell && selectedSpell.support?.combat_mode !== 'long_casting' && <label className="spell-metamagic">
          超魔 · 术法点 {sorceryPoints}
          <select aria-label="超魔选择" value={metamagic} onChange={event => setMetaChoice({spell:selectedSpell.name,value:event.target.value})}>
            <option value="">普通施法</option>
            {learnedMetamagic.includes('quickened') && <option value="quickened" disabled={sorceryPoints < 2 || /bonus|reaction|附赠|反应/i.test(selectedSpell.casting_time || '')}>瞬发 · 2 点 · 附赠动作</option>}
            {learnedMetamagic.includes('extended') && <option value="extended" disabled={sorceryPoints < 1 || !['Guidance','Resistance','Bless','Hold Person','Entangle','Web','Faerie Fire','Blindness/Deafness','Fear','Silence','Hex',"Hunter's Mark",'Divine Favor','Bane','Disguise Self'].includes(selectedSpell.name_en)}>延时 · 1 点 · 持续时间翻倍</option>}
            {learnedMetamagic.includes('distant') && supportsDistantSpell(selectedSpell) && <option value="distant"
              disabled={sorceryPoints < metamagicCosts.distant}>远程 · 1 点 · 30 尺</option>}
            {learnedMetamagic.includes('twinned') && supportsTwinnedSpell(selectedSpell) && <option value="twinned"
              disabled={sorceryPoints < metamagicPointCost('twinned', level)}>{`孪生 · ${level} 点 · 两个触及目标`}</option>}
            {learnedMetamagic.includes('subtle') && <option value="subtle"
              disabled={sorceryPoints < metamagicCosts.subtle || !selectedSpell.component_definition?.spell_id}>精妙 · 1 点 · 免言语和姿势</option>}
          </select>
          {metamagic && metamagicCost <= sorceryPoints && <small>{`确认施法时消耗 ${metamagicCost} 点，剩余 ${sorceryPoints - metamagicCost} 点。`}</small>}
          {metamagic === 'subtle' && selectedSpell.component_definition?.components?.includes('M') &&
            <small>仍须提供材料，施法可能被察觉并遭到反制。</small>}
        </label>}
        {twinned && <div className="spell-metamagic">
          {['第一个孪生目标', '第二个孪生目标'].map((label, index) => {
            const candidates = twinnedCandidates.filter(([id]) => id !== pairedTargets[1 - index])
            const value = candidates.some(([id]) => id === pairedTargets[index]) ? pairedTargets[index] : ''
            return <label key={label}>{label}
              <select value={value} onChange={event => {
                const ids = [...pairedTargets]
                ids[index] = event.target.value
                setTwinnedChoice({ spell: selectedSpell.name, first: ids[0], second: ids[1] })
              }}>
                <option value="">请选择</option>
                {candidates.map(([id, entity]) => <option key={id} value={id}>{entity.name}</option>)}
              </select>
            </label>
          })}
        </div>}
        {banishing && <BanishmentTargetPicker combat={combat} ids={banishIds} level={level}
          onChange={ids => setBanishChoice({ key: banishKey, ids })} />}
        {acidSplash && <AcidSplashTargetPicker combat={combat} ids={acidIds}
          onChange={ids => setAcidChoice({ key: acidKey, ids })} />}
        {needsPoint && <SpellPointPicker key={selectedSpell.name} combat={combat} playerId={playerId}
          directional={thunderwave || lightningBolt || colorSpray} allowBlockedDirection={lightningBolt || colorSpray}
          allowBlockedCenter={iceStorm || sphere || slow} fireball={candidateFireball}
          teleport={teleport} sleep={sleep} value={teleport ? selectedPoint : sphere || slow ? sphereAim(planarAoe, '0') : planarAoe}
          onChange={key => {
            setPointChoice({ spell: selectedSpell.name, key })
            if (usesLockedPreview) previewLockedPoint(key)
          }} />}
        {slow && <fieldset className="banishment-target-picker">
          <legend>缓慢术受术者 · 已选 {slowIds.length} / 6</legend>
          <SlowCubePlacementFields placement={slowPlacement} onChange={updateSlowPlacement} />
          {lockedCenter && <div className="banishment-target-options">{slowOptions.map(id => <label key={id}>
            <input type="checkbox" checked={slowIds.includes(id)} disabled={!slowIds.includes(id) && slowIds.length === 6}
              onChange={() => setSlowChoice({ aim: slowAim, ids: slowIds.includes(id)
                ? slowIds.filter(value => value !== id) : [...slowIds, id] })} />
            {combat.entities[id].name || id}
          </label>)}</div>}
        </fieldset>}
        {sphere && <label>{sleep ? '睡眠术' : '混乱术'}球心高度（尺）
          <input type="number" min={0} max={10000} step={1} value={sphereHeight} onChange={event => {
            const height = event.target.value
            setSphereHeight(height)
            if (lockedCenter) onSpellHover?.(effectiveSpell, sphereAim(lockedCenter, height), level)
          }} />
        </label>}
        {shatter && <p role="status">碎裂术按格子中心计算 10 尺圆形范围，墙体阻断；也可能影响友军和自己。范围内的全体生物及非魔法、未穿戴携带的合格物体均会结算。</p>}
        {iceStorm && <div>
          <label>冰风暴圆心高度
            <select value={iceStormTop ? '40' : '0'} onChange={event => {
              const top = event.target.value === '40'
              setIceStormOriginChoice(top ? selectedSpell.name : null)
              previewLockedPoint(lockedCenter, top)
            }}>
              <option value="0">底面 · 地面</option>
              <option value="40">顶面 · 40 尺</option>
            </select>
          </label>
          <p>半径 20 尺、高 40 尺的圆柱覆盖其中的生物与移动区域。空范围也会留下冰雹，持续到你下回合结束。</p>
          {iceStormShape?.intercepted && <p role="status">完全掩护挡住选点，圆心预计落在墙前 ({iceStormShape.center.x}, {iceStormShape.center.y})。</p>}
        </div>}
        {fireball && <p role="status">选择 150 尺内的爆点。火球影响 20 尺半径内的全体生物，也会影响友军和自己，并点燃未穿戴、未携带的可燃物体。火焰可以绕角；实际爆点、受影响生物与物体以服务器结算为准。</p>}
        {burningHands && <div>
          <p role="status">灼热之手沿所选八方向形成 15 尺锥形，格中心落在锥内才纳入，墙体阻断。范围内所有生物分别豁免，友军也会受影响；未穿戴、未携带的可燃物体会被点燃，不造成物体伤害。</p>
          <p>姿势成分需要双手；战争施法者仅放宽持武器或盾牌的手，真正免除姿势成分时无需手势。当前资格以角色的施法限制为准。</p>
          <label><input type="checkbox" checked={includeOrigin} onChange={event => {
            setOriginChoice({ spell: selectedSpell.name, include: event.target.checked })
            onSpellHover?.({ ...selectedSpell, area_include_origin: event.target.checked })
          }} />包含施法者所在格</label>
        </div>}
        {colorSpray && <div>
          <p role="status">沿选定方向放出 15 尺锥形闪光。{6 + 2 * Math.max(0, level - 1)}d10 生命池按当前生命值从低到高结算，可能影响友军。看不见闪光或已昏迷的生物跳过。失明持续至你下回合结束。</p>
          <label><input type="checkbox" checked={includeOrigin} onChange={event => {
            setOriginChoice({ spell: selectedSpell.name, include: event.target.checked })
            onSpellHover?.({ ...selectedSpell, area_include_origin: event.target.checked })
          }} />包含施法者所在格</label>
        </div>}
        {lightningBolt && <div>
          <p role="status">闪电箭沿所选八方向形成 100 尺长、5 尺宽的直线，格中心与边界计入，实墙及封闭墙角阻断。范围内所有生物分别进行敏捷豁免，友军也会受影响。</p>
          <p>未穿戴、未携带的可燃物体会被点燃，不造成物体伤害；合格物体由服务器结算。</p>
          <label><input type="checkbox" checked={includeOrigin} onChange={event => {
            setOriginChoice({ spell: selectedSpell.name, include: event.target.checked })
            onSpellHover?.({ ...effectiveSpell, area_include_origin: event.target.checked })
          }} />包含施法者所在格</label>
        </div>}
        {thunderwave && <div>
          <p role="status">雷鸣波从施法者所在格向所选八方向延伸 15 尺。按施法者当前高度选取范围，格中心与边界计入，墙体阻断。范围内全部生物进行体质豁免；失败受伤并推离 10 尺，成功减半且不推离。也会影响友军。</p>
          <p>完全在范围内且未固定的可信场景物体自动推移，不造成物体伤害。空域也可施放；雷鸣巨响可在 300 尺内听见。</p>
          <label>范围侧向偏移（尺）<input type="number" min="-7.5" max="7.5" step="any" value={faceOffsetText}
            onChange={event => {
              const value = event.target.value
              setFaceOffsetChoice({ spell: selectedSpell.name, value })
              onSpellHover?.({ ...effectiveSpell, area_face_offset_ft: value.trim() === '' ? NaN : Number(value) })
            }} /></label>
          <small>出发面中心向朝向右侧偏移；可选 -7.5 至 7.5 尺。</small>
          <label><input type="checkbox" checked={includeOrigin} onChange={event => {
            setOriginChoice({ spell: selectedSpell.name, include: event.target.checked })
            onSpellHover?.({ ...effectiveSpell, area_include_origin: event.target.checked })
          }} />包含施法者所在格</label>
          {includeOrigin && <p>你也承受正常伤害与豁免，但不会被自己推离。</p>}
        </div>}
        {initiateAction && <label>治愈创伤资源
          <select value={chosenActionResource?.resource || ''} onChange={event => setInitiatePayment({
            scope: actionScope, resource: event.target.value,
          })}>
            {!chosenActionResource && <option value="">请选择</option>}
            {actionResources.map(({ resource }) => <option key={resource} value={resource}>
              {resource === ARTIFICER_INITIATE_FREE ? '奇械师入门 · 免费施法'
                : resource === ARTIFICER_INITIATE_SLOT ? `奇械师入门 · ${level} 环法术位`
                  : resource === 'magic_initiate' ? '魔法学徒' : `${level} 环法术位`}
            </option>)}
          </select>
        </label>}
        {missileCount ? <SpellMissilePicker id={castPlanId} targets={missileTargets} combat={combat}
          bonus={metamagic === 'quickened'} onChange={(index, value) => setMissileChoice({ key: missileKey,
            targets: missileTargets.map((target, i) => i === index ? value : target) })} />
          : rayCount ? <SpellRayPicker id={castPlanId} targets={rayTargets} combat={combat}
          mode={rayMode} onModeChange={setRayMode}
          bonus={metamagic === 'quickened'} onChange={(index, value) => setRayChoice({key: rayKey,
            targets: rayTargets.map((target, i) => i === index ? value : target)})} />
          : <SpellCastPlan id={castPlanId} plan={castPlan} onResetAoeCenter={() => {
            setPointChoice(null)
            onResetAoeCenter?.()
          }} />}

        {showConsent && <SpellConsentRequest combat={combat} casterId={playerId} targetId={primaryTarget}
          command={consentCommand} />}

        {showBardicSpellSave && (
          <div className="spell-modal-bardic-row" aria-label="Bardic spell save">
            <button
              type="button"
              className="spell-modal-bardic-toggle"
              aria-pressed={useBardicSpellSave}
              onClick={onToggleBardicSpellSave}
              data-active={useBardicSpellSave ? 'true' : 'false'}
            >
              Bardic {useBardicSpellSave ? 'ON' : 'OFF'} · {selectedTargetBardic.die}
            </button>
          </div>
        )}

        {selectedSpell?.support?.combat_mode === 'long_casting' ? <div className="spell-modal-actions">
          <button type="button" className="btn-gold" onClick={() => {
            onClose()
            window.dispatchEvent(new CustomEvent('open-long-casting', { detail: { characterId: playerId } }))
          }}>打开修复术面板</button>
        </div> : <SpellModalActions
          canCast={canCast}
          disabledReason={effectiveCastDisabledReason}
          selectedSpell={selectedSpell}
          level={level}
          onCast={(spell, castLevel) => disguise ? disguisePayment && onCast(spell, castLevel, {
            disguise_cast: disguisePayment,
            ...(metamagic ? { metamagic } : {}),
          }) : illusion ? onCast(spell, 0, {
            illusion_placement: illusionPlacement, ...(metamagic ? { metamagic } : {}),
          }) : twinned ? onCast(spell, castLevel, {
            target_ids: pairedTargets, metamagic,
            ...(explicitInitiate && { spell_resource: chosenActionResource.resource }),
          }) : explicitInitiate && initiateAction ? onCast(spell, castLevel, {
            spell_resource: chosenActionResource.resource, ...(metamagic ? { metamagic } : {}),
          }) : needsPoint || metamagic || rayCount || missileCount || banishing || acidSplash || orb || fireBoltObjectId || plantId
            ? onCast(spell, castLevel, { ...(plantId ? { target_ids: [plantId] } : {}), ...(fireBoltObjectId ? { target_ids: [fireBoltObjectId] } : {}), ...(orb ? { spell_damage_type: orbDamageType } : {}), ...(missileCount ? { target_ids: missileTargets } : {}), ...(banishing ? { target_ids: banishIds } : {}), ...(acidSplash ? { target_ids: acidIds } : {}), ...(slow ? { target_ids: slowIds, area_include_origin: slowPlacement.includeOrigin } : {}), ...(rayCount ? { target_ids: submittedRayTargets, ray_targeting: rayMode } : {}), ...(needsPoint ? (teleport ? { destination: selectedPoint } : { aoe_center: effectiveAoe }) : {}), ...(directionalOrigin ? { area_include_origin: includeOrigin } : {}), ...(thunderwave ? { area_face_offset_ft: faceOffsetFt } : {}), ...(metamagic ? { metamagic } : {}) })
            : onCast(spell, castLevel)}
          onClose={onClose}
        />}
        <ReadySpellControl spell={selectedSpell} level={level} targetId={fireBolt || blight || illusion || disguise ? selectedTarget : primaryTarget} playerId={playerId}
          illusionPlacement={illusionPlacement}
          disguiseCast={disguisePayment}
          disguiseResourceError={disguiseResourceError}
          spellResource={explicitInitiate ? chosenActionResource.resource : null}
          spellResourceError={initiateError || (initiateAction && chosenActionResource?.resource === 'magic_initiate'
            ? '请选择可用于准备施法的资源' : '')}
          spellTargetId={plantId || fireBoltObjectId || undefined}
          aoeCenter={slow && !lockedCenter ? null : effectiveAoe}
          areaIncludeOrigin={slow ? slowPlacement.includeOrigin : includeOrigin}
          areaFaceOffsetFt={faceOffsetFt}
          rayTargeting={rayMode}
          spellDamageType={orb ? orbDamageType : undefined}
          combat={combat} slots={slots} metamagic={metamagic} disabled={readyDisabled || selectionUnavailable} onReady={onReady} />
      </section>
    </div>
  )
}
