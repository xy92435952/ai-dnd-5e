import { featureLabel } from './combatTacticalContext'

export function getLocationGraphSummary(graph) {
  const rawNodes = Array.isArray(graph?.nodes) ? graph.nodes : []
  if (!rawNodes.length) return null

  const currentId = getCurrentLocationId(graph, rawNodes)
  const nodes = getVisibleNodes(rawNodes, currentId)
  if (!nodes.length) return null

  const current = nodes.find(node => String(node.id) === String(currentId))
  if (!current) return null
  const visited = nodes.filter(node => node.visited || node.fog_state === 'explored' || node === current)
  const edges = getVisibleEdges(graph, nodes)
  const templates = getVisibleEncounterTemplates(graph, current.id)
  const currentTemplateIds = new Set(
    Array.isArray(current.encounter_template_ids)
      ? current.encounter_template_ids.map(id => String(id))
      : [],
  )
  const linkedIds = new Set()

  edges.forEach(edge => {
    if (String(edge.from) === String(current.id)) linkedIds.add(String(edge.to))
    if (!edge.oneWay && String(edge.to) === String(current.id)) linkedIds.add(String(edge.from))
  })

  const linkedNames = nodes
    .filter(node => linkedIds.has(String(node.id)))
    .map(node => node.name)
    .filter(Boolean)
  const encounterTemplates = templates.filter(template => {
    const idMatches = currentTemplateIds.has(String(template.id))
    const locationMatches = String(template.location_id) === String(current.id)
    return template.location_id ? locationMatches : idMatches
  })
  const selectedTemplateId = String(graph?.selected_encounter_template_id || '')
  const activeEncounter = encounterTemplates.find(template => (
    template?.selected || (selectedTemplateId && String(template?.id) === selectedTemplateId)
  )) || null
  const nextEncounter = activeEncounter || encounterTemplates.find(template => template.status === 'available') || encounterTemplates[0] || null

  return {
    currentName: current.name || '当前位置',
    currentDescription: current.description || '',
    visitedCount: visited.length || 1,
    totalCount: nodes.length,
    linkedNames,
    encounterCount: encounterTemplates.length,
    nextEncounterName: encounterName(nextEncounter),
    nextEncounterDifficulty: nextEncounter?.difficulty_hint || '',
    nextEncounterEnemies: Array.isArray(nextEncounter?.enemy_names) ? nextEncounter.enemy_names : [],
    nextEncounterActive: Boolean(activeEncounter),
  }
}

function asArray(value) {
  return Array.isArray(value) ? value : []
}

function cleanId(value, fallback) {
  const text = String(value ?? '').trim()
  return text || fallback
}

function getCurrentLocationId(graph, nodes) {
  if (graph?.current_location_id !== undefined) return cleanId(graph.current_location_id, '')
  return cleanId(nodes.find(node => node?.fog_state === 'current')?.id ?? nodes.find(node => node?.visited)?.id, '')
}

function getVisibleNodes(nodes, currentId) {
  return nodes.filter(node => node?.id != null && (
    node.visited === true || node.discovered === true || node.revealed === true || node.public === true
    || ['explored', 'current', 'frontier'].includes(node.fog_state) || String(node.id) === currentId
  ))
}

function encounterName(template) {
  return String(template?.name || '').replace(/\s+Encounter$/i, '遭遇')
}

function isPublicEncounter(template) {
  if (template?.resolved || template?.resolved_at || template?.status === 'resolved') return false
  return Boolean(template?.discovered || template?.revealed || template?.public || template?.selected
    || ['claimed', 'triggered', 'declared'].includes(template?.status))
}

function getVisibleEncounterTemplates(graph, currentId) {
  const currentNode = asArray(graph?.nodes).find(node => String(node?.id) === String(currentId))
  const currentTemplateIds = new Set(
    Array.isArray(currentNode?.encounter_template_ids)
      ? currentNode.encounter_template_ids.map(id => String(id))
      : [],
  )

  return asArray(graph?.encounter_templates)
    .filter(template => template && template.status !== 'resolved' && isPublicEncounter(template))
    .filter(template => {
      const locationId = cleanId(template?.location_id, '')
      const templateId = String(template?.id || '')
      return locationId ? locationId === String(currentId) : currentTemplateIds.has(templateId)
    })
}

function getVisibleMapEncounterTemplates(graph, nodes = []) {
  const visibleNodeIds = new Set(nodes.map(node => String(node?.id || '')))
  const visibleTemplateIds = new Set(
    nodes.flatMap(node => asArray(node?.encounter_template_ids).map(String)),
  )

  return asArray(graph?.encounter_templates)
    .filter(template => template && template.status !== 'resolved' && isPublicEncounter(template))
    .filter(template => {
      const locationId = cleanId(template?.location_id, '')
      const templateId = String(template?.id || '')
      return locationId ? visibleNodeIds.has(locationId) : visibleTemplateIds.has(templateId)
    })
}

const mapLabels = {
  route: '通路', sequence: '相连通路', locked: '上锁通路', stairs: '阶梯', passage: '通道', door: '门扉',
  easy: '简单', moderate: '中等', medium: '中等', hard: '困难', deadly: '致命', normal: '平稳',
  none: '无', light: '轻微', heavy: '严峻', severe: '危急', high: '高', low: '低', extreme: '极高',
  available: '可选', triggered: '已触发', claimed: '已领取', declared: '已声明', active: '已选定',
}

export function mapLabel(value, fallback = '未知') {
  const text = String(value ?? '').trim()
  return mapLabels[text.toLowerCase()] || (/[\u3400-\u9fff]/.test(text) ? text : fallback)
}

function edgeLabel(edge) {
  const label = edge?.label || edge?.name
  return label ? mapLabels[String(label).toLowerCase()] || label : mapLabel(edge?.type, '通路')
}

function isEdgeLocked(edge) {
  return Boolean(edge?.locked || edge?.requires_key || edge?.status === 'locked' || edge?.type === 'locked')
}

function isEdgeHidden(edge) {
  return Boolean(edge?.hidden || edge?.secret || ['hidden', 'secret'].includes(edge?.status) || ['hidden', 'secret'].includes(edge?.type))
}

function getVisibleEdges(graph, nodes) {
  const nodeIds = new Set(nodes.map(node => String(node.id)))
  return asArray(graph?.edges)
    .map((edge, index) => ({
      id: cleanId(edge?.id, `edge_${index}`),
      from: cleanId(edge?.from, ''),
      to: cleanId(edge?.to, ''),
      type: String(edge?.type || 'route'),
      label: edgeLabel(edge),
      locked: isEdgeLocked(edge),
      hidden: isEdgeHidden(edge),
      oneWay: Boolean(edge?.one_way || edge?.oneWay),
      requiresKey: edge?.requires_key ? String(edge.requires_key) : '',
      dc: edge?.dc ?? null,
      checkType: edge?.check_type ? String(edge.check_type) : '',
    }))
    .filter(edge => nodeIds.has(String(edge.from)) && nodeIds.has(String(edge.to)) && !edge.hidden)
}

const checkNames = {
  thieves_tools: '盗贼工具', athletics: '运动', acrobatics: '体操', sleight_of_hand: '巧手',
  perception: '察觉', investigation: '调查', arcana: '奥秘', survival: '求生', stealth: '隐匿',
  insight: '洞悉', religion: '宗教', persuasion: '说服', deception: '欺瞒', intimidation: '威吓',
  strength: '力量', dexterity: '敏捷', intelligence: '智力', wisdom: '感知', charisma: '魅力', constitution: '体质',
  str: '力量', dex: '敏捷', int: '智力', wis: '感知', cha: '魅力', con: '体质',
}

export function checkLabel(route) {
  const key = route.checkType?.toLowerCase().replace(/[ -]/g, '_')
  const name = checkNames[key] || mapLabel(key, '检定')
  return route.dc == null ? name : `${name} DC ${route.dc}`
}

function routeGuidance(route) {
  const gates = []
  if (route.requiresKey) gates.push(`需要${route.requiresKey}`)
  if (route.dc != null || route.checkType) gates.push(checkLabel(route))
  if (gates.length) return `受阻通路 · ${gates.join(' 或 ')}`
  if (route.locked) return '受阻通路'
  if (route.oneWay) return '单向通路'
  return route.destinationVisited ? '已探明通路' : '通往迷雾前沿'
}

export function travelAction(route) {
  const destination = `「${route.destinationName}」`
  return routeIsGated(route) ? `尝试打通前往${destination}的通路` : `前往${destination}`
}

function routeActionHint(route) {
  const options = []
  if (route.requiresKey) options.push(`使用${route.requiresKey}`)
  if (route.dc != null || route.checkType) options.push(`尝试${checkLabel(route)}`)
  const action = options.length ? options.join(' 或 ') : travelAction(route)
  return `下一步 · ${action}${route.oneWay ? '（单向）' : ''}`
}

function routeTone(route) {
  if (route.locked) return 'locked'
  if (route.requiresKey || route.checkType || route.dc != null) return 'gated'
  if (route.oneWay) return 'one-way'
  return route.destinationVisited ? 'known' : 'new'
}

function routeFromEdge(edge, nodeId, nodeById) {
  let destinationId = ''
  let oneWayOut = false
  if (String(edge.from) === String(nodeId)) {
    destinationId = String(edge.to)
    oneWayOut = Boolean(edge.oneWay)
  } else if (String(edge.to) === String(nodeId) && !edge.oneWay) {
    destinationId = String(edge.from)
  }
  if (!destinationId) return null
  const destination = nodeById.get(destinationId)
  if (!destination) return null
  const route = {
    id: edge.id,
    destinationId,
    destinationName: destination.name,
    destinationVisited: Boolean(destination.visited),
    label: edge.label,
    type: edge.type,
    locked: Boolean(edge.locked),
    oneWay: oneWayOut,
    requiresKey: edge.requiresKey,
    dc: edge.dc,
    checkType: edge.checkType,
    destinationEncounterCount: destination.encounterCount || 0,
    destinationEncounterNames: Array.isArray(destination.encounterNames) ? destination.encounterNames : [],
    destinationActiveEncounter: asArray(destination.encounters).some(encounter => encounter?.selected),
  }
  return {
    ...route,
    tone: routeTone(route),
    guidance: routeGuidance(route),
    actionHint: routeActionHint(route),
  }
}

function routeIsGated(route = {}) {
  return Boolean(route.locked || route.requiresKey || route.checkType || route.dc != null || route.tone === 'gated')
}

// Find the first shortest path to every public destination once. Prefer an
// ungated path even if going through a locked door would use fewer steps.
function routePaths(start, nodeById, allowGated) {
  const paths = new Map([[start, []]])
  for (const [id, path] of paths) {
    for (const route of nodeById.get(id)?.routes || []) {
      if (paths.has(route.destinationId) || (!allowGated && routeIsGated(route))) continue
      paths.set(route.destinationId, [...path, route])
    }
  }
  return paths
}

function pathNames(currentId, path = [], nodeById = new Map()) {
  const names = [nodeById.get(String(currentId))?.name]
  path.forEach(route => names.push(route.destinationName))
  return names.filter(Boolean)
}

function travelPlanForNode(node, currentId, nodeById, openPaths, allPaths) {
  const targetId = String(node?.id || '')
  const startId = String(currentId || '')
  if (targetId && targetId === startId) {
    return {
      status: 'current',
      tone: 'current',
      label: '当前所在',
      detail: '队伍正在此处。',
      steps: 0,
      path: pathNames(startId, [], nodeById),
      nextAction: '',
      blocker: null,
    }
  }

  const openPath = openPaths.get(targetId)
  if (openPath) {
    return {
      status: 'reachable',
      tone: 'ready',
      label: '可以抵达',
      detail: `从当前位置出发，途经 ${openPath.length} 段通路。`,
      steps: openPath.length,
      path: pathNames(startId, openPath, nodeById),
      nextRoute: openPath[0],
      nextAction: openPath[0]?.actionHint || '',
      blocker: null,
    }
  }

  const gatedPath = allPaths.get(targetId)
  if (gatedPath) {
    const blocker = gatedPath.find(routeIsGated) || gatedPath[0]
    return {
      status: 'gated',
      tone: 'warn',
      label: '受阻通路',
      detail: blocker?.guidance || '须先开门、寻找钥匙或完成检定。',
      steps: gatedPath.length,
      path: pathNames(startId, gatedPath, nodeById),
      nextRoute: gatedPath[0],
      nextAction: gatedPath[0]?.actionHint || '',
      blocker,
    }
  }

  return {
    status: 'unknown',
    tone: 'muted',
    label: '尚无已知通路',
    detail: '暂未发现从当前位置通往此地的路径。',
    steps: null,
    path: [],
    nextAction: '',
    blocker: null,
  }
}

function encounterCueForNode(node = {}) {
  const encounters = asArray(node.encounters)
  const activeEncounter = encounters.find(encounter => encounter?.selected)
  if (activeEncounter?.name) return `当前遭遇 · ${activeEncounter.name}`

  const names = asArray(node.encounterNames).filter(Boolean)
  if (names.length > 0) {
    const shown = names.slice(0, 2).join(' / ')
    const extra = names.length > 2 ? ` +${names.length - 2}` : ''
    return `前方遭遇 · ${shown}${extra}`
  }

  const count = Number(node.encounterCount || 0)
  if (count > 0) return `前方有 ${count} 场遭遇`
  return ''
}

function mapNodePosition(index, total) {
  const columns = Math.min(4, Math.max(1, Math.ceil(Math.sqrt(total))))
  const rows = Math.max(1, Math.ceil(total / columns))
  const row = Math.floor(index / columns)
  const col = index % columns
  const displayCol = row % 2 === 1 ? columns - 1 - col : col
  const x = columns === 1 ? 50 : 12 + displayCol * (76 / (columns - 1))
  const y = rows === 1 ? 50 : 16 + row * (68 / (rows - 1))
  return { x, y }
}

function encounterView(template, selectedTemplateId = '') {
  const environmentPressure = template?.environment_pressure || template?.party_balance?.environment_pressure || {}
  const selected = Boolean(template?.selected || (selectedTemplateId && String(template?.id) === String(selectedTemplateId)))
  const status = String(template?.status || 'available')
  const enemyNames = asArray(template?.enemy_names).map(String)
  const environmentPressureValue = String(environmentPressure?.pressure || '')
  const difficulty = String(template?.difficulty_hint || '')
  const view = {
    id: String(template?.id || template?.name || ''),
    name: encounterName(template) || '遭遇',
    status,
    selected,
    difficulty,
    xpBudget: template?.xp_budget ?? null,
    enemyNames,
    enemyRoles: asArray(template?.enemy_roles).map(role => ({
      name: String(role?.name || ''),
      role: String(role?.role || ''),
    })).filter(role => role.name || role.role),
    terrain: asArray(template?.terrain).map(featureLabel).filter(Boolean),
    cover: asArray(template?.cover).map(featureLabel).filter(Boolean),
    objectives: asArray(template?.objectives).map(featureLabel).filter(Boolean),
    hazards: asArray(template?.hazards).map(featureLabel).filter(Boolean),
    rewardHints: asArray(template?.reward_hints).map(featureLabel).filter(Boolean),
    tactics: String(template?.tactics || ''),
    environmentPressure: environmentPressureValue,
    environmentPressureTags: environmentPressureTags(environmentPressure),
  }
  return {
    ...view,
    intel: encounterIntel(view),
  }
}

function encounterIntel(encounter = {}) {
  const status = encounter.selected ? 'active' : String(encounter.status || 'available')
  const readiness = {
    active: ['已选定', '下场战斗生效', 'active'],
    available: ['就绪', '可选为下场遭遇', 'ready'],
    triggered: ['已触发', '已进入遭遇', 'muted'],
    claimed: ['已领取', '已处理奖励', 'muted'],
  }[status] || [mapLabel(status, '已知'), '已知遭遇', '']

  const pressure = encounter.environmentPressure || 'normal'
  const pressureTone = ['heavy', 'deadly', 'severe'].includes(String(pressure).toLowerCase()) ? 'warn' : ''
  const enemyCount = encounter.enemyNames?.length || 0

  return [
    { key: 'readiness', label: readiness[0], detail: readiness[1], tone: readiness[2] },
    { key: 'risk', label: '风险', detail: mapLabel(encounter.difficulty), tone: encounter.difficulty ? '' : 'muted' },
    { key: 'environment', label: '环境', detail: mapLabel(pressure), tone: pressureTone },
    {
      key: 'intel',
      label: '情报',
      detail: enemyCount > 0 ? `已知敌人 ${enemyCount} 名` : '敌情未明',
      tone: enemyCount > 0 ? 'ready' : 'muted',
    },
  ]
}

function environmentPressureTags(pressure = {}) {
  const level = String(pressure?.pressure || '')
  if (!level || level === 'none') return []
  const tags = [`环境 · ${mapLabel(level)}`]
  if (pressure.hazards) tags.push(`险情 ${pressure.hazards}`)
  if (pressure.objectives) tags.push(`目标 ${pressure.objectives}`)
  if (pressure.cover || pressure.terrain) {
    tags.push(`地形 ${Number(pressure.cover || 0) + Number(pressure.terrain || 0)}`)
  }
  if (pressure.authored_cells) tags.push(`地格 ${pressure.authored_cells}`)
  return tags
}

export function getLocationGraphMap(graph) {
  const rawNodes = Array.isArray(graph?.nodes) ? graph.nodes : []
  if (!rawNodes.length) return null

  const currentId = getCurrentLocationId(graph, rawNodes)
  const nodesSource = getVisibleNodes(rawNodes, currentId)
  const selectedTemplateId = String(graph?.selected_encounter_template_id || '')
  if (!nodesSource.length) return null
  const templates = getVisibleMapEncounterTemplates(graph, nodesSource)
  const templateIdsByNode = new Map()
  templates.forEach(template => {
    const locationId = cleanId(template?.location_id, '')
    if (!locationId) return
    const bucket = templateIdsByNode.get(locationId) || []
    bucket.push(template)
    templateIdsByNode.set(locationId, bucket)
  })

  const nodes = nodesSource.map((node, index) => {
    const id = cleanId(node?.id, `location_${index}`)
    const directTemplates = templateIdsByNode.get(id) || []
    const nodeTemplateIds = asArray(node?.encounter_template_ids).map(String)
    const referencedTemplates = templates.filter(template => !template.location_id && nodeTemplateIds.includes(String(template?.id)))
    const linkedTemplates = [
      ...new Map(
        [...directTemplates, ...referencedTemplates]
          .map((template, templateIndex) => [String(template?.id || template?.name || templateIndex), template]),
      ).values(),
    ]
    const position = mapNodePosition(index, nodesSource.length)
    return {
      id,
      name: String(node?.name || `地点 ${index + 1}`),
      description: node.visited || id === currentId ? String(node.description || '') : '',
      visited: Boolean(node.visited || node.fog_state === 'explored' || id === currentId),
      pins: { npcs: asArray(node.pins?.npcs), objects: asArray(node.pins?.objects), clues: asArray(node.pins?.clues) },
      current: String(id) === String(currentId),
      source: String(node?.source || ''),
      encounterCount: linkedTemplates.length,
      encounters: linkedTemplates.map(template => encounterView(template, selectedTemplateId)),
      encounterNames: [...new Set(linkedTemplates.map(encounterName).filter(Boolean))],
      x: position.x,
      y: position.y,
    }
  })

  const edges = getVisibleEdges(graph, nodes)
  const nodeById = new Map(nodes.map(node => [node.id, { ...node, routes: [] }]))
  for (const edge of edges) {
    for (const id of new Set([edge.from, edge.to])) {
      const route = routeFromEdge(edge, id, nodeById)
      if (route) nodeById.get(id).routes.push(route)
    }
  }
  const openPaths = routePaths(currentId, nodeById, false)
  const allPaths = routePaths(currentId, nodeById, true)
  const nodesWithTravelPlans = [...nodeById.values()].map(node => {
    const travelPlan = travelPlanForNode(node, currentId, nodeById, openPaths, allPaths)
    return {
      ...node,
      travelPlan: {
        ...travelPlan,
        encounterCue: encounterCueForNode(node),
      },
    }
  })
  const activeEncounter = activeEncounterView(nodesWithTravelPlans)
  return {
    currentId,
    currentNode: nodesWithTravelPlans.find(node => node.current),
    nodes: nodesWithTravelPlans,
    edges,
    visitedCount: nodesWithTravelPlans.filter(node => node.visited).length,
    totalCount: nodesWithTravelPlans.length,
    encounterCount: templates.length,
    activeEncounter,
  }
}

function activeEncounterView(nodes = []) {
  for (const node of nodes) {
    const encounter = asArray(node?.encounters).find(item => item?.selected)
    if (encounter) {
      return {
        id: encounter.id,
        name: encounter.name,
        difficulty: encounter.difficulty,
        locationId: node.id,
        locationName: node.name,
      }
    }
  }
  return null
}
