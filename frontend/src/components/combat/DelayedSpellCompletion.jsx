import { useState } from 'react'
import { buildSpellAoePreview, collectSpellCastTargetIds, sphereAim, spellSphereCenter, slowCubeAim } from '../../utils/combat'
import { fireBoltObjectError, isFireBolt } from '../../utils/fireBolt'
import { blightPlantError, isBlight } from '../../utils/blightPlants'
import BlightPlantTargetPicker from './BlightPlantTargetPicker'
import FireBoltTargetPicker from './FireBoltTargetPicker'
import SpellMissilePicker from './SpellMissilePicker'
import SpellPointPicker from './SpellPointPicker'
import SlowCubePlacementFields from './SlowCubePlacementFields'
import SpellRayPicker from './SpellRayPicker'
import SpellConsentRequest from './SpellConsentRequest'
import { requiresSpellConsent, spellConsentReason } from '../../utils/spellConsent'

const sphereSpells = {
  confusion: { name_en: 'Confusion', level: 4, type: 'control', aoe: true },
  sleep: { name_en: 'Sleep', level: 1, type: 'utility', aoe: true },
}

const areaDirections = {
  '0_-1': '北', '1_-1': '东北', '1_0': '东', '1_1': '东南',
  '0_1': '南', '-1_1': '西南', '-1_0': '西', '-1_-1': '西北',
}

export default function DelayedSpellCompletion({ choice, combat, playerId, selectedTarget, disabled, onComplete,
  consentCommand, consentDisabled }) {
  const spell = { name: choice.spell_name }
  const consentRequired = requiresSpellConsent(spell)
  const originalTargets = choice.target_ids?.length ? choice.target_ids : consentRequired ? [playerId] : []
  const originalTarget = originalTargets[0]
  const selectedReplacement = !choice.target_selection_locked
    && Boolean(selectedTarget && originalTargets.length && !originalTargets.includes(selectedTarget))
  const consentTarget = selectedReplacement ? selectedTarget : originalTarget
  const waitingForOriginalConsent = Boolean(spellConsentReason(spell, combat, playerId, originalTarget))
  const waitingForSelectedConsent = Boolean(spellConsentReason(spell, combat, playerId, selectedTarget))
  const allocation = choice.target_allocation
  const slow = choice.slow_selection
  const shape = choice.area_selection
  const directional = Boolean(shape?.direction)
  const thunderwave = shape?.kind === 'thunderwave'
  const cylinder = shape?.kind === 'ice_storm'
  const sphere = sphereSpells[shape?.kind]
  const sleep = shape?.kind === 'sleep'
  const [direction, setDirection] = useState(shape?.direction)
  const [faceOffset, setFaceOffset] = useState(String(shape?.face_offset_ft ?? 0))
  const [includeOrigin, setIncludeOrigin] = useState(shape?.include_origin)
  const [height, setHeight] = useState(shape?.origin_height ?? 0)
  const [sphereHeight, setSphereHeight] = useState(String(shape?.origin_height ?? 0))
  const offset = Number(faceOffset)
  const offsetValid = faceOffset.trim() !== '' && Number.isFinite(offset) && Math.abs(offset) <= 7.5
  const [point, setPoint] = useState('')
  const [sceneTarget, setSceneTarget] = useState('')
  const fireBolt = isFireBolt({ name: choice.spell_name })
  const blight = isBlight({ name: choice.spell_name })
  const showSceneTarget = (fireBolt && combat?.objects?.length > 0) || (blight && combat?.plants?.length > 0)
  const sceneError = sceneTarget && (fireBolt ? fireBoltObjectError : blightPlantError)({
    combat, id: sceneTarget, playerId,
  })
  const [allocatedIds, setAllocatedIds] = useState(allocation?.targets || [])
  const [slowIds, setSlowIds] = useState(slow?.targets || [])
  const origin = choice.destination || choice.aoe_center
  const originalCell = origin?.split('_').slice(0, 2).join('_').split(':')[0]
  const cell = point || originalCell
  const [savedCubePoint, savedCubeFace = 'bottom'] = (slow ? origin || '' : '').split(':')
  const originalCube = { face: savedCubeFace, height: savedCubePoint.split('_')[2] ?? '0',
    includeOrigin: slow?.include_origin ?? false }
  const [cube, setCube] = useState(originalCube)
  const suffix = cylinder ? (height === 40 ? '_40' : '') : origin?.slice(originalCell?.length)
  const completionPoint = slow ? slowCubeAim(cell, cube) : sphere ? sphereAim(cell, sphereHeight)
    : cell ? cell + suffix : null
  const originalPoint = slow ? slowCubeAim(originalCell, originalCube) : sphere
    ? sphereAim(originalCell, shape.origin_height) : origin
  const sphereCenter = sphere && spellSphereCenter(combat?.entity_positions?.[playerId], completionPoint, combat?.grid_data)
  const moved = Boolean(completionPoint && (!sphere || sphereCenter) && (cylinder
    ? (cell !== originalCell || height !== shape.origin_height)
    : completionPoint !== originalPoint))
  const sphereTargets = sphereCenter ? collectSpellCastTargetIds({
    spell: sphere, level: shape.spell_level, playerId, combat, aoeHover: completionPoint,
  }).map(id => combat.entities[id].name || id) : []
  const complete = aim => onComplete({ delayedSpellId: choice.pending_spell_id, ...aim })
  const changeAllocation = (index, target) => setAllocatedIds(previous =>
    previous.map((id, candidate) => candidate === index ? target : id))

  const slowOptions = slow && completionPoint ? collectSpellCastTargetIds({
    spell: { name_en: 'Slow', type: 'control', level: 3, aoe: true, area_include_origin: cube.includeOrigin },
    playerId, combat, aoeHover: completionPoint, ignoreTargetCap: true,
  }) : []
  const eligibleSlowIds = slowIds.filter(id => slowOptions.includes(id))
  const areaAim = moved ? (choice.destination ? { completionDestination: completionPoint }
    : { completionAoeCenter: completionPoint }) : {}
  const directionAim = directional ? {
    ...(direction !== shape.direction ? { completionAoeDirection: direction } : {}),
    ...(includeOrigin !== shape.include_origin ? { completionAreaIncludeOrigin: includeOrigin } : {}),
    ...(thunderwave && offset !== shape.face_offset_ft ? { completionAreaFaceOffsetFt: offset } : {}),
  } : {}
  const changedCubeOrigin = slow && cube.includeOrigin !== originalCube.includeOrigin
  const changedSlowSelection = slow && (eligibleSlowIds.length !== slow.targets.length ||
    eligibleSlowIds.some(id => !slow.targets.includes(id)))

  return <div className="combat-recovery-banner">
    <span role="status">{choice.spell_name}受迟缓延后。{!choice.available && '下个回合可用动作完成。'}</span>
    {choice.target_selection_locked && <small>
      原施法目标 · {originalTargets.map(id => combat?.entities?.[id]?.name || '原目标').join('、')}
    </small>}
    {choice.available && <>
      <button type="button" className="btn-primary" disabled={disabled || waitingForOriginalConsent}
        onClick={() => complete()}>完成施法</button>
      {selectedReplacement &&
        <button type="button" className="btn-fantasy" disabled={disabled || waitingForSelectedConsent}
          onClick={() => complete({ completionTargetIds: [selectedTarget] })}>改用所选目标完成</button>}
      {showSceneTarget && <details>
        <summary>改选场景目标</summary>
        {fireBolt
          ? <FireBoltTargetPicker combat={combat} creatureId={selectedTarget} objectId={sceneTarget}
            onChange={setSceneTarget} showReadyHint={false} />
          : <BlightPlantTargetPicker combat={combat} creatureId={selectedTarget} plantId={sceneTarget}
            onChange={setSceneTarget} showReadyHint={false} />}
        {sceneError && <small role="status">{sceneError}</small>}
        <button type="button" className="btn-fantasy" disabled={disabled || !sceneTarget || Boolean(sceneError)}
          onClick={() => complete({ completionTargetIds: [sceneTarget] })}>对所选场景目标完成</button>
      </details>}
      {allocation && <details>
        <summary>分配多个目标</summary>
        {allocation.kind === 'missile'
          ? <SpellMissilePicker paid targets={allocatedIds} combat={combat} onChange={changeAllocation} />
          : <SpellRayPicker paid targets={allocatedIds} combat={combat} onChange={changeAllocation} />}
        <button type="button" className="btn-fantasy" disabled={disabled || allocatedIds.some(id => !combat?.entities?.[id])}
          onClick={() => complete({ completionTargetIds: allocatedIds })}>按所选分配完成</button>
      </details>}
      {directional && <details>
        <summary>改选范围</summary>
        <label>法术方向<select value={direction} onChange={event => setDirection(event.target.value)}>
          {Object.entries(areaDirections).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></label>
        {thunderwave && <label>范围侧向偏移（尺）
          <input type="number" min="-7.5" max="7.5" step="any" value={faceOffset}
            onChange={event => setFaceOffset(event.target.value)} />
        </label>}
        <label><input type="checkbox" checked={includeOrigin}
          onChange={event => setIncludeOrigin(event.target.checked)} />包含施法者所在格</label>
        <button type="button" className="btn-fantasy"
          disabled={disabled || !Object.keys(directionAim).length || (thunderwave && !offsetValid)}
          onClick={() => complete(directionAim)}>按新范围完成</button>
      </details>}
      {!directional && originalCell && <details>
        <summary>{slow ? '改选落点或受术者' : '改选落点'}</summary>
        <SpellPointPicker combat={combat} playerId={playerId} teleport={Boolean(choice.destination)}
          allowBlockedCenter={!choice.destination} sleep={sleep} value={cell} onChange={setPoint} />
        {cylinder && <label>冰风暴圆心高度<select value={height} onChange={event => setHeight(Number(event.target.value))}>
          <option value={0}>底面 · 0 尺</option>
          <option value={40}>顶面 · 40 尺</option>
        </select></label>}
        {sphere && <>
          <div className="spell-target-options">
            <label>{sleep ? '睡眠术' : '混乱术'}球心高度（尺）
              <input type="number" min={0} max={10000} step={1} value={sphereHeight}
                onChange={event => setSphereHeight(event.target.value)} />
            </label>
          </div>
          <small role="status">{sphereCenter
            ? '范围预览 · 半径 ' + buildSpellAoePreview(sphere, shape.spell_level).radius * 5
              + ' 尺 · ' + (sphereTargets.join('、') || '没有生物')
            : '请选择 90 尺内的有效球心'}</small>
        </>}
        {slow && <fieldset className="banishment-target-picker" disabled={disabled}>
          <legend>缓慢术受术者 · 已选 {eligibleSlowIds.length} / 6</legend>
          <SlowCubePlacementFields placement={cube} onChange={setCube} />
          <div className="banishment-target-options">
            {slowOptions.map(id => <label key={id}>
              <input type="checkbox" checked={eligibleSlowIds.includes(id)}
                disabled={!eligibleSlowIds.includes(id) && eligibleSlowIds.length === 6}
                onChange={() => setSlowIds(eligibleSlowIds.includes(id)
                  ? eligibleSlowIds.filter(target => target !== id) : [...eligibleSlowIds, id])} />
              {combat.entities[id].name || id}
            </label>)}
          </div>
        </fieldset>}
        <button type="button" className="btn-fantasy"
          disabled={disabled || (slow ? !eligibleSlowIds.length || !(moved || changedCubeOrigin || changedSlowSelection) : !moved)}
          onClick={() => complete(slow ? { ...areaAim, completionTargetIds: eligibleSlowIds,
            ...(changedCubeOrigin ? { completionAreaIncludeOrigin: cube.includeOrigin } : {}),
          } : areaAim)}>
          {slow ? '按所选落点和目标完成' : (cylinder || sphere) ? '按新范围完成' : '在新落点完成'}
        </button>
      </details>}
    </>}
    {consentRequired && combat?.entities?.[consentTarget] &&
      <SpellConsentRequest combat={combat} casterId={playerId} targetId={consentTarget}
        command={consentCommand} disabled={consentDisabled} />}
  </div>
}
