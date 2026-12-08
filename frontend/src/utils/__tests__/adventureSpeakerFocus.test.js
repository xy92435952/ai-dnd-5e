import { describe, expect, it } from 'vitest'
import { portraitAsset, WORLD_ART } from '../characterArt'
import {
  buildStageFocusCandidates,
  deriveSpeakerToneAndLabels,
  detectLogSpeaker,
  ensureEntityStagePortrait,
  resolveAdventureSpeakerStage,
} from '../adventureSpeakerFocus'

const player = { id: 'player', name: '凯恩' }
const companion = { id: 'companion', name: '米拉', race: '精灵', char_class: '游侠', mood: '警觉' }
const guard = { id: 'ella', name: '艾拉', title: '码头守卫', attitude: '友好' }
const bandit = { id: 'bandit', name: '格雷', role: '劫掠者', disposition: 'hostile' }
const merchant = { id: 'merchant', name: '诺拉', role: '商人' }
const partyCharacters = [player, companion]
const openingLine = '"返乡船快到了。" 艾拉迎向你，挥了挥手。'

it('focuses the whisper’s actual party portrait and recovers older whisper entries', () => {
  const entity = { ...companion, portrait: { source: 'builtin', asset_id: 'npc-sailor-v1' } }
  const entry = { id: 'old-whisper', role: 'whisper', content: '船长在说谎。',
    dice_result: { character_id: companion.id, character_name: companion.name, skill_label: '洞悉', passive_score: 17 } }
  const speaker = detectLogSpeaker({ entry, partyCharacters: [player, entity] })
  expect(speaker).toMatchObject({ tone: 'whisper', crownLabel: '✦ 内在回响', moodLabel: '洞悉 · 被动 17', entity })
  const focus = resolveAdventureSpeakerStage({
    partyCharacters: [player, entity], manualFocusKey: 'whisper:old-whisper',
    logs: [entry, ...Array.from({ length: 5 }, () => ({ role: 'system', content: '后来' }))],
  })
  expect(focus.activeKey).toBe('whisper:old-whisper')
  expect(focus.speaker).toEqual(speaker)
})

describe('ensureEntityStagePortrait', () => {
  it('returns null for a missing entity and preserves an existing valid portrait', () => {
    const entity = { ...guard, portrait: { source: 'builtin', asset_id: 'npc-sailor-v1' } }
    expect(ensureEntityStagePortrait(null)).toBeNull()
    expect(ensureEntityStagePortrait(entity, '强盗')).toBe(entity)
  })

  it.each([
    ['BANDIT', 'monster-bandit-v1'],
    ['邪教信徒', 'monster-cultist-v1'],
    ['卫兵', 'npc-guard-v1'],
    ['旅店老板', 'npc-innkeeper-v1'],
    ['铁匠', 'npc-blacksmith-v1'],
    ['船长', 'npc-sailor-v1'],
    ['商人', 'npc-merchant-v1'],
    ['学者', 'npc-scholar-v1'],
    ['祭司', 'npc-priest-v1'],
    ['猎人', 'npc-hunter-v1'],
    ['贵族', 'npc-noble-v1'],
    ['守塔学徒', 'npc-messenger-v1'],
    ['female', 'npc-messenger-v1'],
    ['少女', 'npc-messenger-v1'],
  ])('selects a catalog portrait for %s', (hint, assetId) => {
    const entity = ensureEntityStagePortrait({ name: '艾拉' }, hint)
    expect(entity.portrait).toEqual({ source: 'builtin', asset_id: assetId })
    expect(portraitAsset(entity)?.id).toBe(assetId)
  })

  it.each(['role', 'title', 'description', 'name'])('uses the entity %s as a portrait hint', field => {
    const entity = ensureEntityStagePortrait({ ...guard, title: undefined, [field]: '水手' })
    expect(entity.portrait.asset_id).toBe('npc-sailor-v1')
  })

  it('replaces an invalid portrait with the same NPC asset for a stable ID without mutating the input', () => {
    const entity = Object.freeze({ id: 'unknown', name: '艾拉', portrait: { source: 'builtin', asset_id: 'missing' } })
    const first = ensureEntityStagePortrait(entity)
    const renamed = ensureEntityStagePortrait({ ...entity, name: '伊莎' })

    expect(first).not.toBe(entity)
    expect(first.portrait).toEqual(renamed.portrait)
    expect(WORLD_ART.find(asset => asset.id === first.portrait.asset_id)?.kind).toBe('npc')
    expect(entity.portrait.asset_id).toBe('missing')
  })
})

describe('deriveSpeakerToneAndLabels', () => {
  it('uses ally stance for party members even when their status sounds hostile', () => {
    expect(deriveSpeakerToneAndLabels({ ...companion, status: '战斗中' }, { isPartyMember: true })).toEqual({
      tone: 'ally', crownLabel: '❖ 同行伙伴', moodLabel: '警觉', roleLabel: '精灵 · 游侠',
    })
    expect(deriveSpeakerToneAndLabels({ is_companion: true, is_enemy: true })).toEqual({
      tone: 'ally', crownLabel: '❖ 同行伙伴', moodLabel: '并肩同行', roleLabel: '队伍同伴',
    })
  })

  it('uses hostile stance for public hostility hints and explicit enemies', () => {
    expect(deriveSpeakerToneAndLabels(bandit)).toEqual({
      tone: 'hostile', crownLabel: '⚔ 敌意对峙', moodLabel: 'hostile', roleLabel: '劫掠者',
    })
    expect(deriveSpeakerToneAndLabels({ is_enemy: true })).toEqual({
      tone: 'hostile', crownLabel: '⚔ 敌意对峙', moodLabel: '危险 · 戒备', roleLabel: '敌对目标',
    })
  })

  it('uses neutral stance for other speakers and supplies missing labels', () => {
    expect(deriveSpeakerToneAndLabels(guard)).toEqual({
      tone: 'neutral', crownLabel: '✦ 角色交流', moodLabel: '友好', roleLabel: '码头守卫',
    })
    expect(deriveSpeakerToneAndLabels()).toEqual({
      tone: 'neutral', crownLabel: '✦ 角色交流', moodLabel: '交谈中', roleLabel: '场景人物',
    })
  })
})

describe('detectLogSpeaker', () => {
  it('matches an NPC by public ID or unambiguous name', () => {
    const people = [guard, bandit]
    expect(detectLogSpeaker({ entry: { role: 'npc', speaker_id: guard.id, speaker: bandit.name }, people }))
      .toMatchObject({ name: guard.name, entity: { id: guard.id }, tone: 'neutral' })
    expect(detectLogSpeaker({ entry: { role: 'npc', speaker_id: 'stale-id', speaker: bandit.name }, people }))
      .toMatchObject({ name: bandit.name, tone: 'hostile' })
    expect(detectLogSpeaker({ entry: { role: 'npc', speaker: guard.name }, people: [guard, { ...guard, id: 'other' }] }))
      .toBeNull()
    expect(detectLogSpeaker({ entry: { role: 'npc', speaker: '未知人物', speaker_id: 'unprojected' }, people }))
      .toBeNull()
  })

  it('matches companion IDs and legacy names and creates a stub for an unmatched companion', () => {
    expect(detectLogSpeaker({ entry: { role: 'companion', speaker_id: companion.id }, partyCharacters }))
      .toMatchObject({ name: companion.name, entity: { id: companion.id }, crownLabel: '❖ 同行伙伴' })
    expect(detectLogSpeaker({ entry: { role: 'companion', companion_speaker: companion.name }, partyCharacters }))
      .toMatchObject({ name: companion.name, roleLabel: '精灵 · 游侠' })
    expect(detectLogSpeaker({ entry: { role: 'companion', speaker: '阿兰' }, partyCharacters }))
      .toMatchObject({ name: '阿兰', tone: 'ally', entity: { id: '阿兰', is_companion: true } })
  })

  it.each([
    '艾拉说：“留意脚下。” 米拉回答：“知道了。”',
    '艾拉说："留意脚下。" 米拉回答："知道了。"',
    '艾拉说：「留意脚下。」 米拉回答：「知道了。」',
  ])('takes the last projected speaker in %s', content => {
    const entry = { role: 'dm', content }
    expect(detectLogSpeaker({ entry, people: [guard], partyCharacters }))
      .toMatchObject({ name: companion.name, tone: 'ally', entity: { id: companion.id } })
    expect(detectLogSpeaker({ entry, people: [guard], partyCharacters: [player] }))
      .toMatchObject({ name: guard.name, tone: 'neutral', entity: { id: guard.id } })
  })

  it('extracts the narrative from a legacy JSON log', () => {
    const content = JSON.stringify({ narrative: '艾拉说：“船到了。”', companion_reactions: '米拉' })
    expect(detectLogSpeaker({ entry: { role: 'dm', content }, people: [guard], partyCharacters }))
      .toMatchObject({ name: guard.name })
  })

  it('takes the latest explicit Chinese attribution when public NPCs have yet to arrive', () => {
    const entry = { role: 'dm', content: '「小心脚下。」 格雷说道。 “快上船。” 艾拉低声说道。' }
    expect(detectLogSpeaker({ entry })).toMatchObject({
      key: 'stub:艾拉', name: '艾拉', tone: 'neutral', entity: { id: 'stub:艾拉', role: '场景人物' },
    })
    expect(detectLogSpeaker({ entry, people: [merchant] })).toBeNull()
  })

  it.each([
    { role: 'player', speaker: guard.name, content: '“出发吧。”' },
    { role: 'dm', content: '艾拉挥了挥手。' },
    { role: 'dm', content: '艾说：“留意脚下。”' },
    { role: 'dm', content: '“出发吧。” 凯恩说道。' },
    { role: 'dm', content: '“出发吧”，有人说。' },
  ])('ignores a player action or narration without a qualifying speaker ($content)', entry => {
    expect(detectLogSpeaker({ entry, people: [{ name: '艾' }], partyCharacters })).toBeNull()
    expect(detectLogSpeaker({ entry, partyCharacters })).toBeNull()
  })
})

describe('buildStageFocusCandidates', () => {
  it('prioritizes queue and recent log speakers over the roster, deduplicates, and caps the list at four', () => {
    const candidates = buildStageFocusCandidates({
      people: [merchant, guard, bandit, { id: 'other', name: '博恩' }],
      partyCharacters,
      dialogueQueue: [{ role: 'npc', speaker: guard.name }, { role: 'npc', speaker_id: guard.id }],
      logs: [{ role: 'npc', speaker: guard.name }, { role: 'companion', speaker: companion.name }],
    })

    expect(candidates.map(candidate => candidate.name)).toEqual([guard.name, companion.name, merchant.name, bandit.name])
    expect(candidates.every(candidate => portraitAsset(candidate.entity))).toBe(true)
  })

  it('lists NPCs and non-player companions when no one has spoken', () => {
    const candidates = buildStageFocusCandidates({ people: [guard], partyCharacters })
    expect(candidates.map(({ name, tone }) => [name, tone])).toEqual([[guard.name, 'neutral'], [companion.name, 'ally']])
  })
})

describe('resolveAdventureSpeakerStage', () => {
  it('foregrounds the current NPC segment over a newer companion log and keeps its projected portrait', () => {
    const picturedGuard = { ...guard, portrait: { source: 'builtin', asset_id: 'npc-sailor-v1' } }
    const stage = resolveAdventureSpeakerStage({
      dialogueMode: 'stage',
      dialogueQueue: [{ role: 'companion', speaker: companion.name }, { role: 'npc', speaker_id: guard.id }],
      dialogueIdx: 1,
      logs: [{ role: 'companion', speaker: companion.name }],
      people: [picturedGuard],
      partyCharacters,
    })

    expect(stage).toMatchObject({ mode: 'speaker', activeKey: guard.id, speaker: { name: guard.name, tone: 'neutral' } })
    expect(stage.speaker.entity).toBe(picturedGuard)
    expect(stage.candidates[0]).toBe(stage.speaker)
  })

  it('foregrounds a stage companion with an ally crown', () => {
    const stage = resolveAdventureSpeakerStage({
      dialogueMode: 'stage', dialogueQueue: [{ role: 'companion', speaker: companion.name, text: '跟我来。' }],
      logs: [{ role: 'npc', speaker: bandit.name }], people: [bandit], partyCharacters,
    })

    expect(stage).toMatchObject({
      mode: 'speaker', activeKey: companion.id,
      speaker: { name: companion.name, tone: 'ally', crownLabel: '❖ 同行伙伴', roleLabel: '精灵 · 游侠' },
    })
  })

  it('uses the explicit stage speaker name when the NPC has not been projected', () => {
    const stage = resolveAdventureSpeakerStage({
      dialogueMode: 'stage', dialogueQueue: [{ role: 'npc', speaker: guard.name, speaker_id: 'unprojected' }],
    })
    expect(stage.speaker).toMatchObject({ key: 'stub:艾拉', name: '艾拉', entity: { id: 'stub:艾拉' } })
    expect(portraitAsset(stage.speaker.entity)?.kind).toBe('npc')
  })

  it.each([
    ['a DM log', { logs: [{ role: 'dm', content: openingLine }] }],
    ['the current DM segment', { dialogueMode: 'stage', dialogueQueue: [{ role: 'dm', text: openingLine }] }],
    ['an opening queue quote', { dialogueQueue: [{ role: 'dm', text: openingLine }] }],
  ])('spotlights 艾拉 with a valid builtin portrait from %s', (_source, options) => {
    const stage = resolveAdventureSpeakerStage(options)
    expect(stage).toMatchObject({ mode: 'speaker', activeKey: 'stub:艾拉', speaker: { name: '艾拉', tone: 'neutral' } })
    expect(stage.speaker.entity.portrait.source).toBe('builtin')
    expect(portraitAsset(stage.speaker.entity)?.kind).toBe('npc')
  })

  it('scans four logs newest first when the stage segment has no speaker', () => {
    const logs = [
      { role: 'npc', speaker: merchant.name },
      { role: 'npc', speaker: bandit.name },
      { role: 'npc', speaker: guard.name },
      { role: 'player', speaker: player.name },
      { role: 'dm', content: '天色渐暗。' },
    ]
    const options = { dialogueMode: 'stage', dialogueQueue: [{ role: 'dm', text: '天色渐暗。' }], partyCharacters }
    expect(resolveAdventureSpeakerStage({ ...options, logs, people: [guard, bandit, merchant] }).speaker?.name)
      .toBe(guard.name)
    expect(resolveAdventureSpeakerStage({ ...options, logs, people: [merchant] }))
      .toMatchObject({ mode: 'scene', activeKey: 'scene', speaker: null })
  })

  it('keeps the scene in focus for an opening roster or an older queue quote', () => {
    const firstTurn = resolveAdventureSpeakerStage({ people: [guard], partyCharacters })
    expect(firstTurn).toMatchObject({ mode: 'scene', activeKey: 'scene', speaker: null })
    expect(firstTurn.candidates).toHaveLength(2)

    const laterTurn = resolveAdventureSpeakerStage({
      dialogueQueue: [{ role: 'dm', text: openingLine }], logs: Array(3).fill({ role: 'player' }),
    })
    expect(laterTurn).toMatchObject({ mode: 'scene', activeKey: 'scene', speaker: null })
    expect(laterTurn.candidates[0].name).toBe(guard.name)
  })

  it('honors the scene and candidate overrides and falls back when a selected key is absent', () => {
    const options = { people: [guard], partyCharacters, logs: [{ role: 'npc', speaker: guard.name }] }
    const automatic = resolveAdventureSpeakerStage(options)
    const scene = resolveAdventureSpeakerStage({ ...options, manualFocusKey: 'scene' })
    expect(scene).toEqual({ mode: 'scene', activeKey: 'scene', speaker: null, candidates: automatic.candidates })

    const selected = automatic.candidates.find(candidate => candidate.name === companion.name)
    expect(resolveAdventureSpeakerStage({ ...options, manualFocusKey: selected.key })).toEqual({
      mode: 'speaker', activeKey: selected.key, speaker: selected, candidates: automatic.candidates,
    })
    expect(resolveAdventureSpeakerStage({ ...options, manualFocusKey: 'missing' })).toEqual(automatic)
  })
})
