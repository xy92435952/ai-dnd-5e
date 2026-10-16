import catalog from '../data/characterArtCatalog.json'
import worldCatalog from '../data/worldArtCatalog.json'
import { classKey } from '../components/Crests'

export const CHARACTER_ART = catalog.assets
export const WORLD_ART = worldCatalog.assets
export const BUILTIN_ART = [...CHARACTER_ART, ...WORLD_ART]
export const GENDERS = [['unspecified', '未设定'], ['male', '男性'], ['female', '女性'], ['custom', '自定义']]
export const ART_RACES = { human: '人类', elf: '精灵', dwarf: '矮人', halfling: '半身人', gnome: '侏儒', 'half-elf': '半精灵', 'half-orc': '半兽人', dragonborn: '龙裔', tiefling: '提夫林' }
export const artRaceKey = race => Object.keys(ART_RACES).find(key => key === String(race || '').toLowerCase().replaceAll(' ', '-') || ART_RACES[key] === race) || 'human'
export const defaultPortrait = () => ({ source: 'auto', asset_id: null, crop: { x: 0.5, y: 0, zoom: 1.8 } })
export const genderLabel = entity => entity.gender === 'custom' ? entity.gender_label || '自定义' : GENDERS.find(([key]) => key === entity.gender)?.[1] || '未设定'

export function portraitAsset(entity = {}) {
  if (!entity) return null
  const portrait = entity.portrait || defaultPortrait()
  if (portrait.source === 'module') {
    return /^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(portrait.asset_id || '') && portrait.session_id
      ? { moduleAsset: portrait.asset_id, sessionId: portrait.session_id } : null
  }
  if (portrait.source === 'emblem') return null
  if (portrait.source === 'upload') {
    return /^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(portrait.asset_id || '') ? { upload: portrait.asset_id } : null
  }
  if (portrait.source === 'builtin') return BUILTIN_ART.find(asset => asset.id === portrait.asset_id) || null
  if (entity.is_enemy || portrait.source !== 'auto') return null
  const choices = CHARACTER_ART.filter(asset => asset.class === classKey(entity.char_class, 'unknown') && asset.gender === entity.gender)
  return choices.find(asset => asset.race === artRaceKey(entity.race)) || choices.find(asset => asset.race === 'human') || null
}

export function changeGender(entity, gender) {
  const asset = portraitAsset(entity)
  const reset = entity.portrait?.source === 'builtin' && ['male', 'female'].includes(gender) && ['male', 'female'].includes(asset?.gender) && asset.gender !== gender
  return { ...entity, gender, gender_label: gender === 'custom' ? entity.gender_label || '' : '', ...(reset ? { portrait: defaultPortrait() } : {}) }
}

export function chooseBuiltin(entity, asset) {
  const identity = ['male', 'female'].includes(asset.gender) ? { gender: asset.gender, gender_label: '' } : {}
  return { ...entity, ...identity, portrait: { source: 'builtin', asset_id: asset.id, crop: { ...(asset.crop || defaultPortrait().crop) } } }
}

export function portraitCrop(entity) {
  return entity?.portrait?.crop || portraitAsset(entity)?.crop || defaultPortrait().crop
}

export function portraitCropStyle(crop = {}) {
  const bounded = (value, fallback, min, max) => Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback
  return { objectPosition: `${bounded(crop.x, .5, 0, 1) * 100}% ${bounded(crop.y, 0, 0, 1) * 100}%`,
    transform: `scale(${bounded(crop.zoom, 1.8, 1, 3)})`,
    transformOrigin: `${bounded(crop.x, .5, 0, 1) * 100}% ${bounded(crop.y, 0, 0, 1) * 100}%` }
}
