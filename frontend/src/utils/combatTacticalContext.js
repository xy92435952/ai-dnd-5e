import { getGridTerrainKind } from './combat'

const WALL_KINDS = new Set(['wall', 'cover', 'half_cover', 'three_quarters_cover', 'total_cover', 'blocking', 'blocker', 'opaque'])
const HAZARD_KINDS = new Set(['hazard'])
const DIFFICULT_KINDS = new Set(['difficult', 'difficult_terrain'])

export function buildCombatTacticalContext({ combat, session } = {}) {
  const gridData = combat?.grid_data || {}
  const template = gridData?._encounter_template || {}
  const gameState = session?.game_state || {}
  const encounterBalance = gameState.encounter_balance || {}
  const templateBalance = gameState.last_encounter_template_balance || {}
  const rosterTuning = templateBalance.roster_tuning || null
  const counts = summarizeGridTerrain(gridData)

  const objectives = featureLabels(template.objectives)
  const terrain = featureLabels(template.terrain)
  const cover = featureLabels(template.cover)
  const hazards = featureLabels(template.hazards)
  const enemyRoles = enemyRoleEntries(template.enemy_roles)
  const roleSummary = summarizeRoleCounts(enemyRoles)
  const detailGroups = buildDetailGroups({ objectives, terrain, cover, hazards, counts, roleSummary })

  const title = template.location_name && template.name === `${template.location_name} Encounter`
    ? `${template.location_name}遭遇战`
    : String(template.name || session?.module_name || '遭遇战')
  const difficulty = String(encounterBalance.difficulty || templateBalance.estimated_difficulty || '')
  const environmentPressure = String(templateBalance.environment_pressure?.pressure || '')
  const environmentAdjustedDifficulty = String(templateBalance.environment_adjusted_difficulty || '')
  const targetDifficulty = String(templateBalance.target_difficulty || '')
  const stagedCount = Number(
    rosterTuning?.staged_count
    ?? gameState.last_encounter_template_staged_enemies?.length
    ?? 0,
  )

  return {
    objectiveProgress: combat?.objective_progress || null,
    hasContext: Boolean(
      combat?.objective_progress || template.name
      || objectives.length
      || terrain.length
      || cover.length
      || hazards.length
      || enemyRoles.length
      || difficulty
      || environmentPressure
      || stagedCount
      || counts.cover
      || counts.hazard
      || counts.difficult
      || counts.objective
    ),
    title,
    difficulty,
    environmentPressure,
    environmentAdjustedDifficulty,
    targetDifficulty,
    adjustedXp: encounterBalance.adjusted_xp ?? templateBalance.estimate?.adjusted_xp ?? null,
    stagedCount,
    objectives,
    terrain,
    cover,
    hazards,
    enemyRoles,
    roleSummary,
    detailGroups,
    counts,
  }
}

export function summarizeGridTerrain(gridData = {}) {
  const counts = { cover: 0, difficult: 0, hazard: 0, objective: 0 }
  for (const [key, value] of Object.entries(gridData || {})) {
    if (key.startsWith('_')) continue
    const terrain = getGridTerrainKind(value)
    if (WALL_KINDS.has(terrain)) counts.cover += 1
    else if (HAZARD_KINDS.has(terrain)) counts.hazard += 1
    else if (DIFFICULT_KINDS.has(terrain)) counts.difficult += 1
    else if (terrain === 'objective') counts.objective += 1
  }
  return counts
}

function featureLabels(values) {
  return asArray(values)
    .map(featureLabel)
    .filter(Boolean)
    .slice(0, 4)
}

function buildDetailGroups({ objectives, terrain, cover, hazards, counts, roleSummary }) {
  return [
    detailGroup('roles', '敌职', roleSummary ? [roleSummary] : [], 0, '已识别战术定位'),
    detailGroup('objective', '目标', objectives, counts.objective, '已标记目标'),
    detailGroup('cover', '掩护', cover, counts.cover, '已标记掩护'),
    detailGroup('terrain', '地形', terrain, counts.difficult, '困难地形'),
    detailGroup('hazard', '危险', hazards, counts.hazard, '已标记危险'),
  ].filter(Boolean)
}

function detailGroup(key, label, items = [], count = 0, fallback = '') {
  const visibleItems = items.slice(0, 3)
  const valueParts = visibleItems.length ? visibleItems : (count ? [fallback] : [])
  if (!valueParts.length) return null

  const extraItems = Math.max(items.length - visibleItems.length, 0)
  const meta = []
  if (extraItems > 0) meta.push(`+${extraItems}`)
  if (count > 0) meta.push(`${count} 格`)

  return {
    key,
    label,
    value: [valueParts.join(' / '), ...meta].join(' · '),
    title: items.length ? items.join(' / ') : fallback,
  }
}

const FEATURE_NAMES = {
  'secure the area and survive the threat': '肃清区域并在威胁下生还',
  'open ground': '开阔地面',
  'difficult terrain': '困难地形',
  'low cover': '低矮掩体',
  'scattered cover': '散落掩体',
  'low walls': '矮墙',
  'triggered trap': '触发陷阱',
  'unstable energy': '不稳定能量',
}

export function featureLabel(value) {
  const fields = value && typeof value === 'object' ? value : {}
  const label = String(typeof value === 'string' ? value : (
    fields.label
    || fields.name
    || fields.description
    || fields.terrain
    || fields.type
    || fields.kind
    || fields.category
    || fields.cover_level
    || ''
  )).trim()
  const key = label.toLowerCase().replace(/\.$/, '')
  return Object.hasOwn(FEATURE_NAMES, key) ? FEATURE_NAMES[key] : label
}

function enemyRoleEntries(values) {
  return asArray(values)
    .map(value => {
      if (!value || typeof value !== 'object') return null
      const role = String(value.role || value.tactical_role || '').trim()
      const name = String(value.name || '').trim()
      if (!role && !name) return null
      return {
        name,
        role,
        label: [name, role && formatTacticalRole(role)].filter(Boolean).join(': '),
      }
    })
    .filter(Boolean)
}

function summarizeRoleCounts(entries) {
  if (!entries.length) return ''
  const counts = new Map()
  entries.forEach(entry => {
    const key = entry.role || 'unknown'
    counts.set(key, (counts.get(key) || 0) + 1)
  })
  return [...counts.entries()]
    .map(([role, count]) => `${formatTacticalRole(role)} x${count}`)
    .join(' / ')
}

export function formatTacticalRole(role) {
  const normalized = String(role || '').trim().toLowerCase()
  return ({
    striker: '突击',
    controller: '控制',
    defender: '防卫',
    healer: '治疗',
    skirmisher: '游击',
    planner: '战术行动',
    interceptor: '拦截',
  })[normalized] || role
}

export function getTacticalRoleHint(role) {
  const normalized = String(role || '').trim().toLowerCase()
  return ({
    striker: '倾向攻击可接战目标，行为也取决于其动机与战场目标。',
    controller: '会优先用控制或区域威胁限制行动。',
    defender: '会贴近盟友保护目标，可能用反应制造劣势。',
    healer: '会优先维持敌方队伍血线。',
    skirmisher: '倾向攻击边缘或后排，并在安全时撤步拉开距离。',
  })[normalized] || ''
}

function asArray(value) {
  if (Array.isArray(value)) return value
  return value ? [value] : []
}
