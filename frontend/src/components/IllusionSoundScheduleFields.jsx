import {
  minorIllusionDescriptionLimit, minorIllusionSoundOffsets, minorIllusionSoundVolumes,
} from '../utils/minorIllusion'
import './IllusionSoundScheduleFields.css'

export function IllusionSoundVolumeField({ value = 'normal', onChange, disabled, label = '音量' }) {
  return <label>{label}
    <select value={value} disabled={disabled} onChange={event => onChange(event.target.value)}>
      {Object.entries(minorIllusionSoundVolumes).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
    </select>
  </label>
}

export function IllusionAccompanyingSoundFields({ draft, onChange, disabled }) {
  function edit(change) {
    onChange({ ...draft, ...change })
  }

  return <fieldset className="illusion-sound-schedule" disabled={disabled}>
    <legend>伴随声响</legend>
    <label>伴随声响表现
      <select value={draft.kind} onChange={event => edit({ kind: event.target.value })}>
        <option value="continuous">持续声响</option>
        <option value="scheduled">分段发声</option>
      </select>
    </label>
    {draft.kind === 'scheduled'
      ? <IllusionSoundScheduleFields draft={draft.schedule} onChange={schedule => edit({ schedule })} />
      : <>
        <label>伴随声响描述
          <input value={draft.description} maxLength={minorIllusionDescriptionLimit} required
            onChange={event => edit({ description: event.target.value })} />
        </label>
        <IllusionSoundVolumeField value={draft.volume} onChange={volume => edit({ volume })} />
      </>}
  </fieldset>
}

export default function IllusionSoundScheduleFields({ draft, onChange, disabled = false }) {
  function edit(index, change) {
    onChange(draft.map((cue, i) => i === index ? { ...cue, ...change } : cue))
  }

  function add() {
    const offset = minorIllusionSoundOffsets.find(time => !draft.some(cue => cue.offset_rounds === time))
    if (offset !== undefined) onChange([...draft, { offset_rounds: offset, description: '' }])
  }

  return <fieldset className="illusion-sound-schedule" disabled={disabled}>
    <legend>分段发声</legend>
    <small>从幻象成形时起算。每一段持续一个六秒时段。</small>
    {draft.map((cue, index) => <div className="illusion-sound-cue" key={index}>
      <label>第 {index + 1} 段时点
        <select value={cue.offset_rounds} onChange={event => edit(index, { offset_rounds: Number(event.target.value) })}>
          {minorIllusionSoundOffsets.map(offset => <option key={offset} value={offset}
            disabled={offset !== cue.offset_rounds && draft.some(other => other.offset_rounds === offset)}>
            {offset === 0 ? '成形时' : '成形后 ' + offset * 6 + ' 秒'}
          </option>)}
        </select>
      </label>
      <label>第 {index + 1} 段声响描述
        <input value={cue.description} maxLength={minorIllusionDescriptionLimit} required
          onChange={event => edit(index, { description: event.target.value })} />
      </label>
      <IllusionSoundVolumeField label={'第 ' + (index + 1) + ' 段音量'} value={cue.sound_volume}
        onChange={sound_volume => edit(index, { sound_volume })} />
      {draft.length > 1 && <button type="button" className="btn-ghost" aria-label={'移除第 ' + (index + 1) + ' 段声响'}
        onClick={() => onChange(draft.filter((_, i) => i !== index))}>移除</button>}
    </div>)}
    <button type="button" className="btn-ghost" disabled={draft.length >= minorIllusionSoundOffsets.length}
      onClick={add}>添加一段声响</button>
  </fieldset>
}
