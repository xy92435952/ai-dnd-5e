import { portraitAsset, WORLD_ART } from './characterArt'
import { publicSpeaker } from './publicSpeaker'
import { extractNarrative } from './dialogue'

const PORTRAIT_HINTS = [
  [/bandit|劫掠|盗匪|强盗/i, 'monster-bandit-v1'],
  [/cultist|信徒|邪教/i, 'monster-cultist-v1'],
  [/guard|守卫|卫兵/i, 'npc-guard-v1'],
  [/innkeeper|酒馆|旅店|老板/i, 'npc-innkeeper-v1'],
  [/blacksmith|铁匠/i, 'npc-blacksmith-v1'],
  [/sailor|水手|船员|船长/i, 'npc-sailor-v1'],
  [/merchant|商人/i, 'npc-merchant-v1'],
  [/scholar|学者|法师/i, 'npc-scholar-v1'],
  [/priest|牧师|祭司/i, 'npc-priest-v1'],
  [/hunter|猎人/i, 'npc-hunter-v1'],
  [/noble|贵族/i, 'npc-noble-v1'],
  [/messenger|学徒|守塔|信使|female|少女/i, 'npc-messenger-v1'],
]
const NPC_ART = WORLD_ART.filter(asset => asset.kind === 'npc')
const DIALOGUE_QUOTE = /“[^”]+”|"[^"]+"|「[^」]+」/g
const NPC_ATTRIBUTION = /^\s*([^\s，。！？、“”"「」：:]{2,6}?)(?:迎向你|说道|低声|压低声音|喊道|指向|叹了口气|看着你)/
const RECENT_LOG_COUNT = 4
const MAX_CANDIDATES = 4

export function ensureEntityStagePortrait(entity, fallbackHint = '') {
  if (!entity) return null
  if (portraitAsset(entity)) return entity

  const hints = [entity.role, entity.title, entity.description, entity.name, fallbackHint].join(' ')
  let assetId = PORTRAIT_HINTS.find(([pattern]) => pattern.test(hints))?.[1]
  if (!assetId) {
    const seed = String(entity.id || entity.name || 'npc')
    let hash = 0
    for (let index = 0; index < seed.length; index++) hash += seed.charCodeAt(index)
    assetId = NPC_ART[hash % NPC_ART.length]?.id || 'npc-messenger-v1'
  }
  if (!WORLD_ART.some(asset => asset.id === assetId)) assetId = WORLD_ART[0]?.id
  return { ...entity, portrait: { source: 'builtin', asset_id: assetId } }
}

export function deriveSpeakerToneAndLabels(entity, context = {}) {
  if (context.isCompanion || entity?.is_companion || context.isPartyMember) {
    return {
      tone: 'ally',
      crownLabel: '❖ 同行伙伴',
      moodLabel: entity?.attitude || entity?.mood || '并肩同行',
      roleLabel: [entity?.race, entity?.char_class].filter(Boolean).join(' · ') || '队伍同伴',
    }
  }

  const stance = [entity?.attitude, entity?.disposition, entity?.relationship,
    entity?.status, entity?.role, entity?.title].filter(Boolean).join(' ')
  if (entity?.is_enemy || /敌|hostile|enemy|仇|战|威胁|劫掠|袭击/i.test(stance)) {
    return {
      tone: 'hostile',
      crownLabel: '⚔ 敌意对峙',
      moodLabel: entity?.attitude || entity?.disposition || '危险 · 戒备',
      roleLabel: entity?.title || entity?.role || '敌对目标',
    }
  }

  return {
    tone: 'neutral',
    crownLabel: '✦ 角色交流',
    moodLabel: entity?.attitude || entity?.disposition || '交谈中',
    roleLabel: entity?.title || entity?.role || '场景人物',
  }
}

function toSpeaker(entity, context) {
  if (!entity?.name) return null
  const key = String(entity.id || entity.name)
  return {
    key: key === 'scene' ? 'speaker:scene' : key,
    ...deriveSpeakerToneAndLabels(entity, context),
    name: entity.name,
    entity: ensureEntityStagePortrait(entity),
  }
}

function npcStub(name) {
  return { id: `stub:${name}`, name, role: '场景人物' }
}

function narrativeText(entry) {
  return String(extractNarrative(entry.content || entry.text || ''))
}

function detectNarrativeSpeaker(text, people, partyCharacters) {
  if (text.search(DIALOGUE_QUOTE) === -1) return null

  const companions = partyCharacters.slice(1)
  let lastSpeaker = null
  let lastMention = -1
  for (const entity of [...people, ...companions]) {
    const name = entity?.name
    if (!name || name.length < 2) continue
    const mention = text.lastIndexOf(name)
    const longerMatch = mention === lastMention && lastSpeaker && name.length > lastSpeaker.name.length
    if (mention > lastMention || longerMatch) {
      lastSpeaker = entity
      lastMention = mention
    }
  }
  if (lastSpeaker) return toSpeaker(lastSpeaker, { isCompanion: companions.includes(lastSpeaker) })
  if (people.length > 0) return null

  let attributedName = ''
  for (const quote of text.matchAll(DIALOGUE_QUOTE)) {
    if (quote[0].length < 4 || quote[0].length > 162) continue
    const attribution = text.slice(quote.index + quote[0].length).match(NPC_ATTRIBUTION)
    if (attribution && attribution[1] !== partyCharacters[0]?.name) attributedName = attribution[1]
  }
  return attributedName ? toSpeaker(npcStub(attributedName)) : null
}

export function detectLogSpeaker({ entry, people = [], partyCharacters = [] }) {
  if (entry?.role === 'whisper') {
    const { character_id: characterId, character_name: characterName,
      skill_label: skillLabel, passive_score: passiveScore } = entry.dice_result || {}
    const entity = partyCharacters.find(character => String(character?.id) === String(characterId))
      || { id: characterId, name: characterName }
    const speaker = toSpeaker(entity, { isPartyMember: true })
    return speaker && { ...speaker, key: `whisper:${entry.id || characterId}`, tone: 'whisper',
      crownLabel: '✦ 内在回响', moodLabel: `${skillLabel} · 被动 ${passiveScore}` }
  }

  const name = entry?.speaker || entry?.companion_speaker
  if (entry?.role === 'companion') {
    const entity = publicSpeaker({ ...entry, speaker: name }, people, partyCharacters)
      || (name && partyCharacters.find(character => character?.name === name))
      || (name && { id: name, name, is_companion: true })
    return toSpeaker(entity, { isCompanion: true })
  }
  if (entry?.role === 'npc') {
    const entity = publicSpeaker(entry, people, partyCharacters)
      || (entry.speaker && publicSpeaker({ role: 'npc', speaker: entry.speaker }, people))
    return toSpeaker(entity)
  }
  if (entry?.role === 'dm') return detectNarrativeSpeaker(narrativeText(entry), people, partyCharacters)
  return null
}

function detectStageSpeaker(segment, context) {
  return detectLogSpeaker({ entry: segment, ...context })
    || (segment?.role === 'npc' && segment.speaker ? toSpeaker(npcStub(segment.speaker)) : null)
}

function recentLogSpeakers(logs, context) {
  return logs.slice(-RECENT_LOG_COUNT).reverse()
    .map(entry => detectLogSpeaker({ entry, ...context }))
    .filter(Boolean)
}

function collectStageFocusCandidates(context, dialogueQueue, logSpeakers, activeSpeaker) {
  const candidates = new Map()
  let openingSpeaker = null
  const add = (speaker, fromQuote = false) => {
    if (!speaker || candidates.has(speaker.key) || candidates.size === MAX_CANDIDATES) return
    if (!candidates.size && fromQuote) openingSpeaker = speaker
    candidates.set(speaker.key, speaker)
  }

  add(activeSpeaker)
  for (const segment of dialogueQueue) {
    if (candidates.size === MAX_CANDIDATES) break
    const speaker = detectStageSpeaker(segment, context)
    if (speaker) add(speaker, narrativeText(segment).search(DIALOGUE_QUOTE) !== -1)
  }
  for (const speaker of logSpeakers) add(speaker)
  for (const person of context.people) {
    if (candidates.size === MAX_CANDIDATES) break
    add(toSpeaker(person))
  }
  for (const companion of context.partyCharacters.slice(1)) {
    if (candidates.size === MAX_CANDIDATES) break
    add(toSpeaker(companion, { isCompanion: true }))
  }

  return { candidates: [...candidates.values()], openingSpeaker }
}

export function buildStageFocusCandidates({ people = [], partyCharacters = [], logs = [], dialogueQueue = [] } = {}) {
  const context = { people, partyCharacters }
  return collectStageFocusCandidates(context, dialogueQueue, recentLogSpeakers(logs, context)).candidates
}

export function resolveAdventureSpeakerStage({
  dialogueMode, dialogueQueue = [], dialogueIdx = 0, logs = [], people = [], partyCharacters = [], manualFocusKey = '', stageCue = null,
} = {}) {
  const context = { people, partyCharacters }
  const stageSpeaker = dialogueMode === 'stage' ? detectStageSpeaker(dialogueQueue[dialogueIdx], context) : null
  const logSpeakers = recentLogSpeakers(logs, context)
  const cueName = stageCue?.focus_speaker_name
  const cuePlayer = cueName && partyCharacters.find(character => character.name === cueName
    && String(character.id) === String(stageCue.actor_character_id))
  const cueEntity = cuePlayer || (cueName && publicSpeaker({ role: 'npc', speaker: cueName }, people))
  const autoSpeaker = toSpeaker(cueEntity, { isPartyMember: Boolean(cuePlayer) }) || stageSpeaker || logSpeakers[0]
  const historicWhisper = manualFocusKey.startsWith('whisper:')
    ? detectLogSpeaker({ entry: logs.find(entry => entry.role === 'whisper'
      && `whisper:${entry.id || entry.dice_result?.character_id}` === manualFocusKey), ...context })
    : null
  const { candidates, openingSpeaker } = collectStageFocusCandidates(
    context, dialogueQueue, logSpeakers, historicWhisper || autoSpeaker,
  )

  const speaker = manualFocusKey === 'scene' ? null
    : candidates.find(candidate => candidate.key === manualFocusKey) || autoSpeaker || (logs.length <= 2 && openingSpeaker)
  return speaker
    ? { mode: 'speaker', activeKey: speaker.key, speaker, candidates }
    : { mode: 'scene', activeKey: 'scene', speaker: null, candidates }
}
