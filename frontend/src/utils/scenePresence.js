import { banishmentLabel, isBanished } from './banishment'

export function isSceneAbsent(entity) {
  return entity?.presence?.present === false || isBanished(entity)
}

export function sceneAbsenceLabel(entity) {
  return banishmentLabel(entity) || (isSceneAbsent(entity) ? '不在当前场景' : '')
}

export function sceneActionBlockedReason(entity) {
  return isSceneAbsent(entity)
    ? `${sceneAbsenceLabel(entity)}；请切换至在场队员继续冒险。角色卡和存档仍然保留。` : ''
}
