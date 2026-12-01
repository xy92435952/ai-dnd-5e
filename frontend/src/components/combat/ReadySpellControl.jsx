import { useState } from 'react'
import { isBanishment, isBanished } from '../../utils/banishment'
import { isArmorOfAgathys } from '../../utils/armorOfAgathys'
import { isAcidSplash } from '../../utils/acidSplash'
import { spellRayCount } from '../../utils/spellRays'
import { spellMaterialReason } from '../../utils/spellMaterials'
import { spellConsentReason } from '../../utils/spellConsent'
import { chromaticOrbChoiceError } from '../../utils/chromaticOrb'
import { isFireBolt, fireBoltObject, fireBoltObjectError } from '../../utils/fireBolt'
import { isBlight, blightPlant, blightPlantError } from '../../utils/blightPlants'
import { burningHandsDirection, confusionPoint, fireballSpreadRule, slowCubeFaces, slowTurnError, spellNameMatches, thunderwaveAimIssue, thunderwaveDirection } from '../../utils/combat'
import { hasIceStormCylinder, parseIceStormCenter } from '../../utils/iceStorm'
import {
  availableSorceryPoints, knownMetamagic, metamagicPointCost, subtleMetamagicReason,
  supportsDistantSpell, supportsTwinnedSpell,
} from '../../utils/metamagic'
import { MASK_OF_MANY_FACES } from '../../utils/disguise'
import { ARTIFICER_INITIATE_FREE } from '../../utils/artificerInitiate'
import { minorIllusionPointError } from '../../utils/minorIllusion'

export default function ReadySpellControl({ spell, level, targetId, playerId, combat, slots,
  metamagic, disabled, onReady, rayTargeting, spellDamageType, spellTargetId, aoeCenter, areaIncludeOrigin = false, areaFaceOffsetFt = 0,
  illusionPlacement, disguiseCast, disguiseResourceError = '', spellResource = null, spellResourceError = '' }) {
  const [movementMatch, setMovementMatch] = useState('any_movement')
  const [square, setSquare] = useState({ x: '', y: '', z: '0' })
  if (!spell || !onReady) return null
  if (spell.support?.combat_mode === 'long_casting') return <div className="spell-modal-actions">
    <button type="button" className="btn-fantasy" disabled>准备【{spell.name}】</button>
    <div className="spell-modal-action-status">准备法术的施法时间必须为一个动作；修复术需要一分钟。</div>
  </div>
  const actor = combat?.entities?.[playerId] || combat?.player
  const turn = combat?.turn_states?.[playerId] || {}
  const target = combat?.entities?.[targetId]
  const rays = spellRayCount(spell, level)
  const illusion = spellNameMatches(spell, 'Minor Illusion')
  const disguise = spellNameMatches(spell, 'Disguise Self')
  const appearanceSpell = illusion || disguise
  const triggerMatch = appearanceSpell ? movementMatch : 'any_movement'
  const usesSquare = triggerMatch === 'enters_square'
  const usesDodge = triggerMatch === 'target_dodges'
  const point = { x: Number(square.x), y: Number(square.y), z: Number(square.z) }
  const invalidSquare = usesSquare && (Object.values(square).some(value => value === '')
    || !Number.isInteger(point.x) || point.x < 0 || point.x >= 20
    || !Number.isInteger(point.y) || point.y < 0 || point.y >= 12
    || !Number.isFinite(point.z) || point.z < 0 || point.z > 10000)
  const circumstance = {
    any_movement: '移动', enters_reach: '进入你周围 5 尺内', leaves_reach: '离开你周围 5 尺',
    enters_square: `进入 (${point.x}, ${point.y}) 高度 ${point.z} 尺`, target_dodges: '完成闪避后',
  }[triggerMatch]
  const featDisguise = disguise && disguiseCast?.resource === 'magic_initiate'
  const initiateFree = spellResource === ARTIFICER_INITIATE_FREE
    || (disguise && disguiseCast?.resource === ARTIFICER_INITIATE_FREE)
  const atWillDisguise = disguise && disguiseCast?.resource === MASK_OF_MANY_FACES
  const resourceNote = featDisguise ? '和一次魔法学徒施法'
    : initiateFree ? '和一次奇械师入门免费施法'
    : atWillDisguise ? '，由万面大师随意施放'
    : spell.level > 0 && (!disguise || disguiseCast) ? '和一个所选环级法术位' : ''
  const spentResource = metamagic ? '已支付的施法资源'
    : featDisguise ? '魔法学徒次数'
    : initiateFree ? '奇械师入门免费次数'
    : spell.level > 0 && !atWillDisguise && (!disguise || disguiseCast) ? '法术位' : ''
  const illusionError = illusion ? minorIllusionPointError(illusionPlacement) : ''
  const shatter = spellNameMatches(spell, 'Shatter')
  const confusion = spellNameMatches(spell, 'Confusion')
  const sleep = spellNameMatches(spell, 'Sleep')
  const slow = spellNameMatches(spell, 'Slow')
  const [cubePoint, cubeFace = 'bottom', extra] = String(aoeCenter || '').split(':')
  const validSlowAim = extra === undefined && Object.hasOwn(slowCubeFaces, cubeFace) && confusionPoint(cubePoint)
  const fireball = spellNameMatches(spell, 'Fireball')
  const burningHands = spellNameMatches(spell, 'Burning Hands')
  const colorSpray = spellNameMatches(spell, 'Color Spray')
  const thunderwave = spellNameMatches(spell, 'Thunderwave')
  const lightningBolt = spellNameMatches(spell, 'Lightning Bolt')
  const iceStorm = hasIceStormCylinder(spell)
  const iceStormCenter = iceStorm ? parseIceStormCenter(aoeCenter) : null
  const position = combat?.entity_positions?.[playerId]
  const direction = thunderwave || colorSpray ? thunderwaveDirection(position, aoeCenter)
    : burningHands || lightningBolt ? burningHandsDirection(position, aoeCenter) : null
  const validCenter = typeof aoeCenter === 'string' && /^\d+_\d+$/.test(aoeCenter)
  const centerCoordinates = validCenter ? aoeCenter.split('_').map(Number) : []
  const validFireballCenter = validCenter && centerCoordinates[0] < 20 && centerCoordinates[1] < 12
  const objectId = isFireBolt(spell) ? spellTargetId : null
  const object = fireBoltObject(combat, objectId)
  const plantId = isBlight(spell) ? spellTargetId : null
  const plant = blightPlant(combat, plantId)
  const subtle = metamagic === 'subtle'
  const extended = disguise && metamagic === 'extended'
  const distant = supportsDistantSpell(spell) && metamagic === 'distant'
  const twinned = supportsTwinnedSpell(spell) && metamagic === 'twinned'
  const metamagicCost = metamagicPointCost(metamagic, level)
  const components = spell.component_definition?.components
  const needsVerbal = Array.isArray(components) ? components.includes('V') : !illusion
  const unobservable = subtle && Array.isArray(components) && !components.includes('M') && !spell.material_component
  const slot = ['1st', '2nd', '3rd', '4th', '5th', '6th', '7th', '8th', '9th'][level - 1]
  const slowReason = slowTurnError(actor, turn, 'action')
  const reason = disabled ? '请先完成当前操作'
    : isBanished(actor) || isBanished(target) ? '离场生物不能准备或成为触发目标'
    : spell.support?.combat_mode === 'unavailable' ? '此法术尚未接入战斗效果'
    : fireball && !fireballSpreadRule(spell) ? '当前尚未开放火球术准备'
    : (spell.aoe && !illusion && !shatter && !fireball && !burningHands && !thunderwave && !lightningBolt && !iceStorm && !confusion && !slow && !sleep && !colorSpray) || spell.teleport_range || (/self|自身/i.test(String(spell.range)) && !disguise && !isArmorOfAgathys(spell) && !burningHands && !thunderwave && !lightningBolt && !colorSpray) ? '当前准备法术使用单个触发目标'
    : /bonus|reaction|附赠|反应/i.test(spell.casting_time || '') ? '准备法术的施法时间必须为一个动作'
    : !target || targetId === playerId ? '先在棋盘选择另一名生物作为移动触发目标'
    : invalidSquare ? '请选择战场内有效的触发格和高度'
    : spellResourceError ? spellResourceError
    : disguise && !disguiseCast ? disguiseResourceError || '请选择有效的外观和施法资源'
    : illusionError ? illusionError
    : slow && !validSlowAim ? '先选择缓慢术的立方原点和出发面'
    : (confusion || sleep) && !confusionPoint(aoeCenter) ? '先选择固定球心'
    : shatter && !validCenter ? '先选择碎裂术的固定范围中心'
    : fireball && !validFireballCenter ? '先选择棋盘内的火球术爆点'
    : iceStorm && !iceStormCenter ? '先选择冰风暴的固定圆心'
    : (burningHands || lightningBolt || colorSpray) && !direction ? '先选择不同于施法者所在格的方向点'
    : thunderwave && thunderwaveAimIssue(combat?.entity_positions?.[playerId], aoeCenter, areaFaceOffsetFt) ? thunderwaveAimIssue(combat?.entity_positions?.[playerId], aoeCenter, areaFaceOffsetFt)
    : metamagic && !subtle && !extended && !distant && !twinned ? '此准备法术仅支持精妙超魔，请选择普通施法或精妙法术'
    : (extended || distant || twinned) && !knownMetamagic(actor).includes(metamagic)
      ? `尚未学会${twinned ? '孪生' : distant ? '远程' : '延时'}法术`
    : (extended || distant || twinned) && availableSorceryPoints(actor) < metamagicCost ? '术法点不足'
    : slowReason ? slowReason
    : turn.action_used ? '本回合动作已使用'
    : spell.level > 0 && turn.bonus_spell_cast ? '本回合施放附赠动作法术后只能再施放动作戏法'
    : needsVerbal && !subtle && actor?.conditions?.includes('silenced') ? '沉默中无法准备需要言语成分的法术'
    : actor?.class_resources?.wild_shape_active && (actor.level || 1) < 18 ? '野性变身中不能准备法术'
    : spell.level > 0 && !disguise && !initiateFree && !(slots?.[slot] > 0) ? '没有所选环级的法术位'
    : (plantId ? blightPlantError({ combat, id: plantId, playerId, checkRange: false })
      : objectId ? fireBoltObjectError({ combat, id: objectId, playerId, checkRange: false }) : '')
      || chromaticOrbChoiceError(spell, spellDamageType) || (subtle ? subtleMetamagicReason(actor) : '')
      || spellMaterialReason(spell, actor, metamagic, spellResource) || spellConsentReason(spell, combat, playerId, targetId)
  const declare = () => {
    const castLevel = spell.level === 0 ? 0 : level
    const placement = illusion ? { illusion_placement: illusionPlacement }
      : disguise ? { disguise_cast: disguiseCast }
      : plantId || objectId ? { spell_target_id: plantId || objectId }
      : slow ? { aoe_center: aoeCenter, area_include_origin: areaIncludeOrigin }
      : shatter || fireball || iceStorm || confusion || sleep ? { aoe_center: aoeCenter }
      : burningHands || thunderwave || lightningBolt || colorSpray ? { aoe_direction: direction, area_include_origin: areaIncludeOrigin,
        ...(thunderwave ? { area_face_offset_ft: areaFaceOffsetFt } : {}) }
      : spellDamageType ? { spell_damage_type: spellDamageType }
      : rays && rayTargeting ? { ray_targeting: rayTargeting } : null
    const options = { ...placement, ...(metamagic && { metamagic }),
      ...(spellResource && { spell_resource: spellResource }),
      ...(usesDodge && { trigger: 'target_dodges' }),
      ...(!usesDodge && triggerMatch !== 'any_movement' && { trigger_match: triggerMatch }),
      ...(usesSquare && { trigger_square: point }),
    }
    if (Object.keys(options).length) return onReady(spell, castLevel, targetId, options)
    return onReady(spell, castLevel, targetId)
  }
  return <div className="spell-modal-actions" aria-label="准备所选法术">
    {appearanceSpell && <div className="spell-metamagic">
      <label>准备触发条件
        <select value={movementMatch} onChange={event => setMovementMatch(event.target.value)} disabled={disabled}>
          <option value="any_movement">指定生物移动</option>
          <option value="enters_reach">指定生物进入 5 尺内</option>
          <option value="leaves_reach">指定生物离开 5 尺</option>
          <option value="enters_square">指定生物进入指定格</option>
          <option value="target_dodges">指定生物完成闪避</option>
        </select>
      </label>
      {usesSquare && [['x', '触发横格', 19], ['y', '触发纵格', 11], ['z', '触发高度（尺）', 10000]]
        .map(([axis, label, max]) => <label key={axis}>{label}
          <input type="number" min="0" max={max} step={axis === 'z' ? 'any' : 1}
            disabled={disabled} value={square[axis]}
            onChange={event => setSquare({ ...square, [axis]: event.target.value })} />
        </label>)}
    </div>}
    <button type="button" className="btn-fantasy" disabled={Boolean(reason)} title={reason || '消耗动作准备，满足触发条件时再选择是否释放'}
      onClick={declare}>准备【{spell.name}】</button>
    <div className="spell-modal-action-status">
      {reason || `等待${target.name || '目标'}${circumstance}${usesDodge ? '' : '时'}选择释放。${rays ? (rayTargeting === 'sequential' ? `第一束射向触发目标，剩余 ${rays - 1} 束可逐束另选目标。` : `全部 ${rays} 束射线集中该目标。`) : ''}`}
      {isArmorOfAgathys(spell) && ' 释放时只为你自己提供临时生命，移动生物只是触发目标。'}
      {disguise && ' 释放时只改变自己的外观，移动生物只是触发者。'}
      {distant && ' 释放时重新检查 30 尺射程。'}
      {twinned && ' 释放时选择两个可触及的生物，移动生物只负责触发。'}
      {illusion && ' 保留幻象表现和落点，释放时检查当时的射程与路径。'}
      {isAcidSplash(spell) && ' 释放时保留移动触发目标，可再选一个与其相距不超过 5 尺的可见生物。'}
      {sleep && ' 保留所选球心，释放时按当时范围内生物的生命值结算。'}
      {slow && validSlowAim && ' 保留所选立方原点和出发面。释放时从范围内选择 1–6 名生物，移动生物只负责触发。'}
      {shatter && validCenter && ` 释放时以固定中心 (${aoeCenter.replace('_', ', ')}) 结算当时范围内的全体生物，以及非魔法且未穿戴、未携带的合格物体；移动生物只是触发者。`}
      {iceStormCenter && ` 释放时验证固定圆心 (${iceStormCenter.x}, ${iceStormCenter.y}，高度 ${iceStormCenter.z} 尺) 并结算当时范围；移动生物只是触发者。`}
      {fireball && validFireballCenter && ` 保存所选爆点 (${aoeCenter.replace('_', ', ')})；释放时检查射程与路径，以实际爆点结算当时受影响的全体生物，并点燃未穿戴、未携带的可燃物体；移动生物只是触发者。`}
      {burningHands && direction && ` 保存所选方向 (${direction.replace('_', ', ')})；释放时以你当时的位置为原点，按此方向结算锥内所有生物及可燃物体。${areaIncludeOrigin ? '包含' : '不包含'}你所在格；移动生物只是触发者。`}
      {colorSpray && direction && ' 释放时从你所在格沿原方向结算当时可见闪光的生物，移动生物只负责触发。'}
      {lightningBolt && direction && ` 保存方向 (${direction.replace('_', ', ')})；释放时以你当时的位置为原点，结算长 100 尺、宽 5 尺线内全体生物与可燃物体。${areaIncludeOrigin ? '包含' : '不包含'}你所在格；移动生物只是触发者。`}
      {thunderwave && direction && ` 保存方向 (${direction.replace('_', ', ')}) 和范围侧向偏移 ${areaFaceOffsetFt} 尺；释放时以你当时的位置为原点，结算立方内全部生物和完全在范围内的未固定物体。${areaIncludeOrigin ? '包含' : '不包含'}你所在格；你不被自己推离，移动生物只是触发者。`}
      {objectId && ` 释放时攻击物体【${object?.name || '原物体'}】；${target?.name || '当前生物'}仅作为移动触发者。`}
      {plantId && ` 释放时作用于植物【${plant?.name || '原植物'}】，届时检查视线与射程；${target?.name || '当前生物'}仅作为移动触发者。`}
      {' '}现在消耗动作{resourceNote}{metamagicCost ? `，另消耗 ${metamagicCost} 点术法点` : ''}，并开始专注；触发时消耗反应。
      射程在释放时检查。{spentResource && `未释放或失去专注不会退还${spentResource}。`}
      {unobservable ? '准备时的施法成分已免除，无法被察觉或反制。' : '准备时可能被反制；后续释放不会再次触发施法反制。'}
      {isBanishment(spell) && ' 当前准备放逐只作用于移动触发目标，升环不会自动追加目标。'}
      {actor?.concentration && ' 这会结束当前专注。'}
    </div>
  </div>
}
