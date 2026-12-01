export const minorIllusionOptions = {
  image: { chest: '木箱', chair: '木椅', footprints: '足迹' },
  sound: { bell: '铃声', footsteps: '脚步声', rustle: '轻微窸窣声' },
}

export const minorIllusionSoundVolumes = { whisper: '耳语', normal: '普通音量', scream: '尖叫' }
export const minorIllusionDescriptionLimit = 200
export const minorIllusionSoundOffsets = Array.from({ length: 10 }, (_, index) => index)
export const initialMinorIllusionSoundDraft = [{ offset_rounds: 0, description: '' }]
export const initialAccompanyingSoundDraft = {
  kind: 'continuous', description: '', volume: 'normal', schedule: initialMinorIllusionSoundDraft,
}

export function validMinorIllusionDescription(value) {
  const text = typeof value === 'string' ? value.trim() : ''
  return Boolean(text && text.length <= minorIllusionDescriptionLimit && !/[\p{Cc}\p{Zl}\p{Zp}]/u.test(text))
}

export function parseMinorIllusionSoundSchedule(draft) {
  if (!Array.isArray(draft) || !draft.length || draft.length > minorIllusionSoundOffsets.length) return null
  const offsets = draft.map(cue => cue.offset_rounds)
  if (new Set(offsets).size !== offsets.length || !offsets.every(offset => minorIllusionSoundOffsets.includes(offset))
      || !draft.every(cue => validMinorIllusionDescription(cue.description)
        && (cue.sound_volume == null || Object.hasOwn(minorIllusionSoundVolumes, cue.sound_volume)))) return null
  return draft.map(({ offset_rounds, description, sound_volume }) => ({ offset_rounds, description: description.trim(),
    ...(sound_volume && sound_volume !== 'normal' && { sound_volume }),
  }))
    .sort((left, right) => left.offset_rounds - right.offset_rounds)
}

export function parseAccompanyingSound(draft) {
  if (draft.kind === 'scheduled') {
    const schedule = parseMinorIllusionSoundSchedule(draft.schedule)
    return schedule ? { sound_schedule: schedule } : null
  }
  if (!validMinorIllusionDescription(draft.description)) return null
  return { description: draft.description.trim(),
    ...(draft.volume !== 'normal' && { sound_volume: draft.volume }) }
}

export function minorIllusionPointError(placement) {
  if (!placement || !Object.hasOwn(minorIllusionOptions, placement.mode)
      || (!['custom', 'scheduled'].includes(placement.option_id)
        && !Object.hasOwn(minorIllusionOptions[placement.mode], placement.option_id))) {
    return '请选择幻象形式和表现'
  }
  if (placement.sound_volume != null && (placement.mode !== 'sound' || placement.option_id === 'scheduled'
      || !Object.hasOwn(minorIllusionSoundVolumes, placement.sound_volume))) return '请选择有效的声响音量'
  if (placement.option_id === 'scheduled'
      && (placement.mode !== 'sound' || !parseMinorIllusionSoundSchedule(placement.sound_schedule))) {
    return '请填写每一段声响，并选择不同的发声时点'
  }
  if (placement.option_id === 'custom' && !validMinorIllusionDescription(placement.illusion_description)) {
    return '请输入一行有效的幻象描述'
  }
  const { point } = placement
  if (!point || !Number.isInteger(point.x) || point.x < 0 || point.x >= 20
      || !Number.isInteger(point.y) || point.y < 0 || point.y >= 12
      || !Number.isFinite(point.z) || point.z < 0 || point.z > 10000) {
    return '请选择战场内有效的幻象落点'
  }
  return ''
}

export function minorIllusionPlacementError(placement, origin) {
  const pointError = minorIllusionPointError(placement)
  if (pointError) return pointError
  const { point } = placement
  if (!origin || !Number.isInteger(origin.x) || !Number.isInteger(origin.y)) return '当前角色缺少可信的战场位置'
  if (Math.max(5 * Math.abs(point.x - origin.x), 5 * Math.abs(point.y - origin.y), Math.abs(point.z - (origin.z ?? 0))) > 30) {
    return '次级幻象的落点须在30尺内'
  }
  return ''
}
