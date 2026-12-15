import sceneArtCatalog from '../data/sceneArtCatalog.json'

const ASSETS = new Map(sceneArtCatalog.assets.map(asset => [asset.id, asset]))
const ENVIRONMENTS = new Map(sceneArtCatalog.assets.map(asset => [asset.environment, asset]))

function inferEnvironment(location) {
  if (/沙漠|雪|冰|热带|异界|幻境|梦境|沙海|沙丘|现代|熔岩|火山|水下|王座|宫殿|desert|snow|\bice\b|tropical|astral|dream|modern|lava|underwater|throne/i.test(location)) return null
  if (/(?:酒馆|旅店大厅|客栈大厅)$|\b(?:tavern|inn common room)$/i.test(location)) return 'tavern'
  if (!/地下|洞|underwater|underground/i.test(location) && /(?:码头|港口|海港)$|\b(?:harbor|harbour|dock|docks|quay)$/i.test(location)) return 'harbor'
  if (/(?:普通房间|储物间|储藏室|杂物间)$|\b(?:ordinary room|storage room|storeroom|utility room)$/i.test(location)) return 'room'
  if (/(?:洞穴|岩洞)$|\b(?:cave|cavern)$/i.test(location)) return 'cave'
  if (/(?:地下通道|地下走廊|石砌地道)$|\b(?:underground passage|stone tunnel)$/i.test(location)) return 'underground'
  if (/(?:林间营地|野外营地)$|\b(?:woodland camp|wilderness camp|forest camp)$/i.test(location)) return 'camp'
  if (/(?:石砌厅堂|石砌大厅|石砌拱廊|石厅|石殿|石柱大厅)$|\b(?:stone hall|stone arcade|vaulted stone hall)$/i.test(location)) return 'stone'
  if (/酒馆|客栈|房间|储物|洞|地窖|地下|塔|店|屋|矿|tavern|inn\b|room|cave|cellar|tower|shop|house|mine/i.test(location)) return null
  if (/(?:森林|林地|树林|林间空地|林间小径|林缘|林道)$|\b(?:forest|woodland|woods|forest clearing|woodland path)$/i.test(location)) return 'woodland'
  if (/(?:村庄|村落|小镇|城镇|村|镇|街道|街巷|广场)$|\b(?:village|town|town square|village square)$/i.test(location)) return 'settlement'
  return null
}

function currentNode(graph) {
  const current = graph?.current_location_id
  if (!Array.isArray(graph?.nodes)) return null
  return graph.nodes.find(node => node && (current == null
    ? node.fog_state === 'current'
    : node.id != null && String(node.id) === String(current)))
}

// No inference from free text or adjacent locations. Only the server's public
// projection of the party's current location may override the combat theme.
export function publicBattleEnvironment(session) {
  const state = session?.game_state
  const visual = session?.scene_visual ?? state?.scene_visual
  if (typeof visual?.environment === 'string') return visual.environment
  const graph = state?.location_graph ?? session?.exploration_map ?? state?.exploration_map
  const node = currentNode(graph) ?? graph?.current_location
  if (!node || node.hidden || node.secret || node.visibility?.scope === 'dm') return undefined
  if (node.fog_state && node.fog_state !== 'current') return undefined
  if (graph.current_location_id != null && String(graph.current_location_id) !== String(node.id)) return undefined
  const tag = node.visual?.environment ?? node.environment
  return typeof tag === 'string' ? tag : undefined
}

// Use only the current public location label, never descriptions, quests,
// nearby graph nodes, or module text that might contain unrevealed facts.
export function getAdventureSceneArt(scene = {}, currentScene = '', graph = null) {
  const node = currentNode(graph)
  const location = String(scene?.location || node?.name || currentScene || '').trim()
  // An action can briefly update scene_vibe before a refreshed graph arrives.
  // Do not carry the previous scene's author override into that interval.
  const matchesNode = node && (!scene?.location || location === String(node.name).trim() || (scene.location_id && String(scene.location_id) === String(node.id)))
  const visual = matchesNode && node.visual && typeof node.visual === 'object' ? node.visual : {}
  const explicitAsset = ASSETS.get(visual.asset_id)
  const neutral = visual.asset_id === 'none' || (!explicitAsset && visual.environment === 'neutral')
  const asset = neutral ? null : explicitAsset || ENVIRONMENTS.get(visual.environment) || ENVIRONMENTS.get(inferEnvironment(location))
  const time = String(scene?.time_of_day || '').trim().toLowerCase()
  const tone = /^(夜晚|深夜|夜间|午夜|night|midnight)$/.test(time) ? 'night'
    : /^(黎明|黄昏|傍晚|dawn|dusk|evening)$/.test(time) ? 'dusk' : 'day'
  const tension = String(scene?.tension || '')
  const danger = /^(危险|致命|dangerous|deadly)$/i.test(tension)
  if (!asset) return { id: null, tone, danger, location }
  const { id, library } = asset
  const root = `/assets/${library}`
  return { id, tone, danger, location, src: `${root}/${id}-1280.webp`, srcSet: `${root}/${id}-640.webp 640w, ${root}/${id}-1280.webp 1280w` }
}

const CLASS_LABELS = { fighter: '战士', wizard: '法师', cleric: '牧师', rogue: '游荡者', paladin: '圣武士', ranger: '游侠', barbarian: '野蛮人', bard: '吟游诗人', druid: '德鲁伊', sorcerer: '术士', warlock: '邪术师', monk: '武僧' }
export function characterIdentity(member) {
  const characterClass = String(member?.char_class || '')
  return [CLASS_LABELS[characterClass.toLowerCase()] || characterClass, member?.level ? `${member.level} 级` : ''].filter(Boolean).join(' · ')
}

export function characterHealth(member) {
  const current = Number.isFinite(member?.hp_current) ? member.hp_current : 0
  const max = member?.hp_max || member?.derived?.hp_max || current || 1
  return { current, max, percent: Math.max(0, Math.min(100, current / max * 100)) }
}
