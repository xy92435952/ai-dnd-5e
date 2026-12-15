// Only resolve presentation data from the public entity snapshot. Keep the
// rules/view-model layer free of Three.js so the 2D renderer stays lightweight.
export const miniatureLabels = {
  paladin: '圣武士', fighter: '战士', barbarian: '野蛮人', rogue: '游荡者', ranger: '游侠',
  monk: '武僧', cleric: '牧师', druid: '德鲁伊', bard: '吟游诗人', wizard: '法师',
  sorcerer: '术士', warlock: '邪术师', artificer: '奇械师',
  keeper: '提灯守卫', guard: '城镇守卫', civilian: '城镇学者', goblin: '哥布林', orc: '兽人',
  ogre: '食人魔', skeleton: '骷髅', zombie: '僵尸', ghost: '幽魂', wolf: '狼', spider: '巨蜘蛛',
  cultist: '邪教徒', mimic: '宝箱怪', gelatinous_cube: '胶质方块', owlbear: '枭熊', rat: '巨鼠', bat: '巨蝙蝠',
}

const aliases = {
  paladin: '圣骑士', rogue: '盗贼', ranger: '猎人|hunter', barbarian: '蛮战士|狂战士',
  warlock: '契约师', cleric: '祭司|priest', fighter: '佣兵|mercenary', artificer: '工匠法师',
  keeper: '雾港提灯守卫|灯塔守卫|水手|sailor|lighthouse keeper', guard: '卫兵|守卫|守卫兵',
  civilian: '平民|学者|工匠|店主|铁匠|村民|农夫|商人|贵族|信使|酒馆老板|innkeeper|merchant|scholar|artisan|shopkeeper|blacksmith|noble|farmer|messenger',
  goblin: '狗头人|kobold|地精', orc: '半兽人|大地精|熊地精|豺狼人|gnoll|hobbit|hobgoblin|bugbear',
  ogre: '巨魔|troll', zombie: '丧尸|食尸鬼|ghoul', ghost: '幽灵|幽魂|亡魂|specter|spectre',
  wolf: '恐狼|灰狼|野狼|熊|棕熊|黑熊|野猪|bear|boar|dire wolf|brown bear',
  spider: '蜘蛛|giant spider', cultist: '盗匪|山贼|强盗|匪徒|bandit',
  mimic: '拟形怪|模仿怪|宝箱怪', gelatinous_cube: '凝胶立方体|凝胶怪|胶质立方体|gelatinous cube',
  rat: 'giant rat', bat: 'giant bat', owlbear: '猫头鹰熊',
}

const normalize = value => typeof value === 'string' ? value.trim().toLowerCase().replace(/[-_]+/g, ' ') : ''
const keys = new Map()
for (const [id, label] of Object.entries(miniatureLabels)) {
  for (const alias of [id, label, ...(aliases[id]?.split('|') || [])]) keys.set(normalize(alias), id)
}
// A descriptive title like ‘骷髅守卫’ must not conceal the creature family.
const monsterFamilies = new Set(['goblin', 'orc', 'ogre', 'skeleton', 'zombie', 'ghost', 'wolf', 'spider',
  'mimic', 'gelatinous_cube', 'owlbear', 'rat', 'bat'])
const tokens = [...keys].sort(([a, left], [b, right]) =>
  Number(monsterFamilies.has(right)) - Number(monsterFamilies.has(left)) || b.length - a.length)
  .map(([key, id]) => ({
    key, id, pattern: /^[a-z ]+$/.test(key) ? new RegExp('(?:^|[^a-z])' + key + '(?=$|[^a-z])') : null,
  }))

function match(value) {
  const text = normalize(value)
  if (!text) return null
  if (keys.has(text)) return keys.get(text)
  return tokens.find(({ key, pattern }) => pattern ? pattern.test(text) : key.length >= 2 && text.includes(key))?.id
}

function portraitPreset(id) {
  if (typeof id !== 'string') return null
  // Match catalogue keys, never an arbitrary upload filename.
  const key = id.toLowerCase().replace(/^(npc|monster)-/, '').replace(/-v\d+$/, '').replace(/-(female|male|unspecified)$/, '')
  const hero = key.replace(/^(elf|dwarf|halfling|gnome|half-elf|half-orc|dragonborn|tiefling)-/, '')
  return keys.get(normalize(key)) || keys.get(hero)
}

export function resolveMiniatureSpec(entity, { mode = 'hybrid', candidate } = {}) {
  if (!entity || mode === 'standee') return { format: 'card' }
  const custom = entity.miniature
  const upload = custom?.source === 'upload' && custom.asset_id
  if (custom?.source === 'standee' || (!upload && mode === 'mixed' && (entity.is_enemy || entity.side === 'enemy'))) {
    return { format: 'card' }
  }
  if (candidate) return candidate
  if (custom?.format === 'card' || custom === 'card' || custom === 'standee') return { format: 'card' }
  const preset = keys.get(normalize(typeof custom === 'string' ? custom : custom?.preset ?? custom?.preset_id ?? custom?.key))
    || portraitPreset(entity.portrait?.asset_id)
    || match(entity.char_class) || match(entity.type) || match(entity.creature_type)
    || match(entity.name) || (entity.true_name_revealed !== false && match(entity.true_name))
    || (upload && 'fighter')
  if (!preset) return { format: 'card' }
  const spec = { format: 'sculpt', preset: preset === 'gelatinous_cube' ? 'mimic' : preset }
  if (preset === 'gelatinous_cube' || (preset === 'mimic' && custom?.variant === 'cube')) spec.variant = 'cube'
  if (['paint', 'brass', 'basalt', 'ivory'].includes(custom?.finish)) spec.finish = custom.finish
  if (Number.isFinite(custom?.scale)) spec.scale = Math.max(.6, Math.min(1.6, custom.scale))
  if (upload) spec.assetId = upload
  if (Number.isFinite(custom?.facing_deg)) spec.facingOffset = custom.facing_deg * Math.PI / 180
  if (Number.isFinite(custom?.facingYaw)) spec.facingYaw = custom.facingYaw
  return spec
}
