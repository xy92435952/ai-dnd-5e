import axios from 'axios'
import { createMiniatureApi } from './miniatures'
import { createCharacterCommands } from './characterCommands'
import { createAdventureCommands } from './adventureCommands'
import { createAdventureActionStream } from './adventureActionStream'
import { createLongCastingCommands } from './longCastingCommands'
import { createExplorationApproachCommands } from './explorationApproachCommands'
import { createExplorationAreaCommands } from './explorationSleepCommands'
import { createWorldBanishmentReturnCommands } from './worldBanishmentReturnCommands'
import { createWorldBanishmentSiteCommands } from './worldBanishmentSiteCommands'
import { spellReactionMetamagic } from '../utils/metamagic'
import { reactionFeatUsesSlot, selectedReactionFeatSource } from '../utils/combatReactionPrompt'
import { setUser } from '../hooks/useUser'

const api = axios.create({
  baseURL: '/api',
  timeout: 120000,
})

// 请求拦截器：自动附加 JWT token
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

// 响应拦截器
api.interceptors.response.use(
  (res) => res.data,
  (err) => {
    // 401 = token 过期或无效 → 跳转登录
    if (err.response?.status === 401) {
      const token = localStorage.getItem('token')
      const headers = err.config?.headers
      const authorization = headers?.get?.('Authorization') ?? headers?.Authorization
      if (!token || authorization === `Bearer ${token}`) {
        localStorage.removeItem('token')
        setUser(null)
        if (window.location.pathname !== '/login') {
          window.location.href = '/login'
        }
      }
    }
    const msg = err.response?.data?.detail || err.message || '请求失败'
    const error = new Error(typeof msg === 'string' ? msg : '请求内容无效，请刷新后重试')
    error.status = err.response?.status
    return Promise.reject(error)
  }
)

// ── 认证 ──────────────────────────────────────────────────
export const authApi = {
  register: (username, password, displayName) =>
    api.post('/auth/register', { username, password, display_name: displayName }),
  login: (username, password) =>
    api.post('/auth/login', { username, password }),
}

export const ttsApi = {
  capabilities: () => api.get('/tts/capabilities', { timeout: 10000 }),
  synthesize: (text, role, signal) => api.post('/tts/synthesize', { text, role },
    { signal, responseType: 'blob', timeout: 30000 }),
}

// ── 模组 ──────────────────────────────────────────────────
export const modulesApi = {
  compileStudio: data => api.post('/modules/studio/compile', data),
  publishStudio: modulePackage => api.post('/modules/studio/publish', { module_package: modulePackage }),
  starter: () => api.post('/modules/starter'),
  upload: (file, generateArt = false) => {
    const form = new FormData()
    form.append('file', file)
    if (generateArt) form.append('generate_art', 'true')
    return api.post('/modules/upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },
  list:   () => api.get('/modules/'),
  get:    (id) => api.get(`/modules/${id}`),
  delete: (id) => api.delete(`/modules/${id}`),
}

const characterCommands = createCharacterCommands(api)
const streamAction = createAdventureActionStream({
  token: () => localStorage.getItem('token'),
  onUnauthorized: requestToken => {
    if (localStorage.getItem('token') === requestToken) {
      localStorage.removeItem('token')
      setUser(null)
      if (window.location.pathname !== '/login') window.location.href = '/login'
    }
  },
})
const adventureCommands = createAdventureCommands(api, { streamAction })
const longCastingCommands = createLongCastingCommands(api)
const explorationSleepCommands = createExplorationAreaCommands(api)
const explorationColorSprayCommands = createExplorationAreaCommands(api, undefined, 'color-spray')
const narrativeCantripCommands = createExplorationAreaCommands(api, undefined, 'narrative-cantrip')
const approachCommands = createExplorationApproachCommands(api)
const worldReturnCommands = createWorldBanishmentReturnCommands(api)
const worldSiteCommands = createWorldBanishmentSiteCommands(api)

function portraitRequest(promise) {
  return promise.catch(error => {
    if (/timeout|Network Error|Failed to fetch/i.test(error.message)) {
      throw new Error('图片连接中断或等待超时，请检查网络。若已选择过文件，请先打开已上传图库确认结果。')
    }
    throw error
  })
}

// ── 角色 ──────────────────────────────────────────────────
export const feedbackApi = {
  submit: data => api.post('/feedback/reports', data),
  mine: (sessionId, signal) => api.get('/feedback/reports/mine', { params: { session_id: sessionId, limit: 20 }, signal }),
}

export const charactersApi = {
  ...createMiniatureApi(api),
  quickDraft: (data, signal) => api.post('/characters/quick-draft', data, { signal }),
  veterans: signal => api.get('/characters/veterans', { signal }),
  updateAppearance: (id, data) => api.patch(`/characters/${id}/appearance`, data),
  portraitBlob: (id, signal) => api.get(`/characters/portraits/${id}`, { responseType: 'blob', signal }),
  portraitLibrary: signal => portraitRequest(api.get('/characters/portraits/library', { signal, timeout: 20000 })),
  deletePortrait: id => api.delete(`/characters/portraits/${id}`),
  uploadPortrait: (file, signal) => {
    const form = new FormData()
    form.append('file', file)
    return portraitRequest(api.post('/characters/portraits/upload', form, { signal, timeout: 60000 }))
  },
  options:        () => api.get('/characters/options'),
  create:         (data) => api.post('/characters/create', data),
  generateParty:  (data) => api.post('/characters/generate-party', data),
  get:            (id) => characterCommands.read(id),
  mageArmorOptions: id => api.get(`/characters/${id}/mage-armor`),
  learnRacialCantrip: (id, params) => characterCommands.run(id, 'post', 'racial-cantrip', params),
  learnIllusionCantrip: (id, params) => characterCommands.run(id, 'post', 'illusion-cantrip', params),
  learnMetamagic: (id, params) => characterCommands.run(id, 'post', 'metamagic', params),
  learnEldritchInvocation: (id, params) => characterCommands.run(id, 'post', 'eldritch-invocations', params),
  learnPactTome: (id, params) => characterCommands.run(id, 'post', 'pact-tome', params),
  learnMagicalSecrets: (id, params) => characterCommands.run(id, 'post', 'magical-secrets', params),
  replacePactTome: (id, params) => characterCommands.run(id, 'post', 'pact-tome/replacement', params),
  mageArmor: (id, params) => characterCommands.run(id, 'post', 'mage-armor', params),
  prepareSpells:  (id, preparedSpells) =>
    characterCommands.run(id, 'patch', 'prepared-spells', { prepared_spells: preparedSpells }),
}

// ── 游戏 ──────────────────────────────────────────────────

/** @typedef {import('../types/api-responses').SessionListItem} SessionListItem */
/** @typedef {import('../types/api-responses').SessionDetail} SessionDetail */
/** @typedef {import('../types/api-responses').PlayerActionResponse} PlayerActionResponse */
/** @typedef {import('../types/api-responses').SkillCheckResult} SkillCheckResult */
/** @typedef {import('../types/api-responses').RestResponse} RestResponse */
/** @typedef {import('../types/api-responses').CombatStateResponse} CombatStateResponse */
/** @typedef {import('../types/api-responses').SkillBarResponse} SkillBarResponse */

export const gameApi = {
  getChronicle: (sessionId, signal) => api.get(`/game/sessions/${sessionId}/chronicle`, { signal }),
  commemorateChronicle: (sessionId, characterId) => api.post(`/game/sessions/${sessionId}/chronicle/commemorate`,
    characterId ? { character_id: characterId } : {}),
  longCastingView: longCastingCommands.view,
  longCastingCommand: longCastingCommands.run,
  recoverLongCasting: longCastingCommands.recover,
  pendingLongCasting: longCastingCommands.pending,
  explorationSleepView: explorationSleepCommands.view,
  castExplorationSleep: explorationSleepCommands.cast,
  recoverExplorationSleep: explorationSleepCommands.recover,
  pendingExplorationSleep: explorationSleepCommands.pending,
  explorationColorSprayView: explorationColorSprayCommands.view,
  castExplorationColorSpray: explorationColorSprayCommands.cast,
  recoverExplorationColorSpray: explorationColorSprayCommands.recover,
  pendingExplorationColorSpray: explorationColorSprayCommands.pending,
  narrativeCantripView: narrativeCantripCommands.view,
  castNarrativeCantrip: narrativeCantripCommands.cast,
  recoverNarrativeCantrip: narrativeCantripCommands.recover,
  pendingNarrativeCantrip: narrativeCantripCommands.pending,
  approachView: approachCommands.view,
  approachTarget: approachCommands.run,
  recoverApproach: approachCommands.recover,
  pendingApproach: approachCommands.pending,
  worldReturnsView: worldReturnCommands.view,
  resolveWorldReturn: worldReturnCommands.run,
  endWorldBanishmentConcentration: (session, actor, user, identity) => worldReturnCommands.run(session, actor, user, identity, 'end_concentration'),
  recoverWorldReturn: worldReturnCommands.recover,
  pendingWorldReturn: worldReturnCommands.pending,
  worldReturnSiteView: worldSiteCommands.view,
  reviewWorldReturnSite: worldSiteCommands.run,
  recoverWorldReturnSite: worldSiteCommands.recover,
  pendingWorldReturnSite: worldSiteCommands.pending,
  // 会话管理
  createSession:  (data) => api.post('/game/sessions', data),
  shareWhisper: (sessionId, logId) => api.post(`/game/sessions/${sessionId}/whispers/${logId}/share`),

  /** @returns {Promise<SessionListItem[]>} */
  listSessions:   () => api.get('/game/sessions'),

  /**
   * @param {string} id
   * @returns {Promise<SessionDetail>}
   */
  getSession: async id => adventureCommands.reconcile(id, await api.get(`/game/sessions/${id}`, { timeout: 15000 })),

  deleteSession:  (id) => api.delete(`/game/sessions/${id}`),

  /**
   * 主行动（探索 + 战斗统一入口）
   * @param {{session_id: string, action_text: string, action_source?: 'human_input'|'ai_generated_choice'|'system_action'|'ai_takeover', idempotency_key?: string}} data
   * @returns {Promise<PlayerActionResponse>}
   */
  action: (data, streamCallbacks) => data.combat_id ? api.post('/game/action', data) : adventureCommands.run(data, streamCallbacks),
  pendingAction: adventureCommands.pending,
  retryableAction: adventureCommands.retryable,
  actionDraft: adventureCommands.draft,
  inspectActionResult: adventureCommands.inspect,
  recoverAction: adventureCommands.recover,
  acknowledgeUnknownAction: adventureCommands.acknowledgeUnknown,

  /**
   * 技能检定（本地掷骰，联动 needs_check）
   * @param {{session_id:string, character_id:string, skill:string, dc:number, d20_value?:number, second_d20_value?:number|null, use_lucky?:boolean, lucky_d20_value?:number|null}} data
   * @returns {Promise<SkillCheckResult>}
   */
  skillCheck: (data) => api.post('/game/skill-check', data),
  helpCheck: (sessionId, checkId, helperId, reason) => api.post(
    `/game/sessions/${sessionId}/checks/${checkId}/help`, { helper_character_id: helperId, reason }),
  reactToCheck: (sessionId, checkId, emote) => api.post(
    `/game/sessions/${sessionId}/checks/${checkId}/react`, { emote }),

  /**
   * 休息（长 / 短）
   * @param {string} sessionId
   * @param {'long'|'short'} restType
   * @returns {Promise<RestResponse>}
   */
  rest: (sessionId, restType = 'long', options = {}) =>
    api.post(`/game/sessions/${sessionId}/rest?rest_type=${restType}`, options),
  restHitDie: (sessionId, restId, options) =>
    api.post(`/game/sessions/${sessionId}/rest/${restId}/hit-die`, options),
  importProgression: sessionId => api.post(`/game/sessions/${sessionId}/progression/import`),

  // 战役档案
  saveCheckpoint: (sessionId) => api.post(`/game/sessions/${sessionId}/checkpoint`),
  getCheckpoint:  (sessionId) => api.get(`/game/sessions/${sessionId}/checkpoint`),

  // 战役日志
  generateJournal: (sessionId) => api.post(`/game/sessions/${sessionId}/journal`),
  getLoot: (sessionId) => api.get(`/game/sessions/${sessionId}/loot`),
  claimLoot: (sessionId, characterId, lootId, claimMode = 'claim') =>
    api.post(`/game/sessions/${sessionId}/loot/claim`, {
      character_id: characterId,
      loot_id: lootId,
      ...(claimMode && claimMode !== 'claim' ? { claim_mode: claimMode } : {}),
    }),
  selectEncounterTemplate: (sessionId, templateId) =>
    api.post(`/game/sessions/${sessionId}/encounter-template/select`, {
      template_id: templateId,
    }),
  useExplorationReaction: (sessionId, reactionType, characterId = null, promptId = null, options = {}) => {
    const shieldSource = reactionType === 'shield' && options.shieldSource === 'magic_initiate' ? options.shieldSource : null
    const absorbElementsSource = reactionType === 'absorb_elements'
      ? selectedReactionFeatSource(options.absorbElementsSource) : null
    const featherFallSource = reactionType === 'feather_fall'
      ? selectedReactionFeatSource(options.featherFallSource) : null
    const hasSlot = !shieldSource && reactionFeatUsesSlot(absorbElementsSource ?? featherFallSource) && reactionType !== 'decline'
      && options.spellSlotLevel != null
    return api.post(`/game/sessions/${sessionId}/exploration-reaction`, {
      reaction_type: reactionType,
      ...(characterId ? { character_id: characterId } : {}),
      ...(promptId ? { prompt_id: promptId } : {}),
      ...(options.indomitableDie ? { indomitable_die: options.indomitableDie } : {}),
      ...(hasSlot ? { spell_slot_level: options.spellSlotLevel } : {}),
      ...(shieldSource ? { shield_source: shieldSource } : {}),
      ...(absorbElementsSource ? { absorb_elements_source: absorbElementsSource } : {}),
      ...spellReactionMetamagic(reactionType, options),
      ...(featherFallSource ? { feather_fall_source: featherFallSource } : {}),
      ...(options.targetIds ? { target_ids: options.targetIds } : {}),
      ...(options.targetId ? { target_id: options.targetId } : {}),
    })
  },
  setCharacterController: (sessionId, characterId, kind, policy = 'assist') =>
    api.post(`/game/sessions/${sessionId}/characters/${characterId}/controller`, { kind, policy }),

  /**
   * 多人模式：让 AI 替断线的当前发言者出招（仅 last_seen > 30s 的离线玩家）
   * @param {string} sessionId
   * @returns {Promise<PlayerActionResponse>}
   */
  aiTakeover: (sessionId, request = {}) => api.post(`/game/sessions/${sessionId}/ai-takeover`, request),

  /**
   * 战斗
   * @param {string} sessionId
   * @returns {Promise<CombatStateResponse>}
   */
  getCombat:    (sessionId) => api.get(`/game/combat/${sessionId}`, { timeout: 15000 }),
  combatAction: (sessionId, actionText, targetId = null, isRanged = false, isOffhand = false, expectedTurnToken = null, combatId = null) =>
    api.post(`/game/combat/${sessionId}/action`, {
      request_id: crypto.randomUUID(),
      action_text: actionText,
      target_id:   targetId,
      is_ranged:   isRanged,
      is_offhand:  isOffhand,
      ...(combatId ? { combat_id: combatId } : {}),
      ...(expectedTurnToken ? { expected_turn_token: expectedTurnToken } : {}),
    }),
  interactProp: (sessionId, intent) => api.post(`/game/combat/${sessionId}/prop-interact`, intent),
  parley: (sessionId, intent) => api.post(`/game/combat/${sessionId}/parley`, intent),
  attackRoll: (sessionId, intent) =>
    api.post(`/game/combat/${sessionId}/attack-roll`, {
      request_id: intent.request_id,
      combat_id: intent.combat_id,
      expected_turn_token: intent.expected_turn_token,
      entity_id: intent.entity_id,
      target_id: intent.target_id,
      action_type: intent.action_type || 'melee',
      is_offhand: Boolean(intent.is_offhand),
      ...(intent.use_war_magic ? { use_war_magic: true } : {}),
      ...(intent.non_lethal ? { non_lethal: true } : {}),
      weapon_name: intent.weapon_name || null,
      use_lucky: Boolean(intent.use_lucky),
      use_bardic_inspiration: Boolean(intent.use_bardic_inspiration),
    }),
  damageRoll: (sessionId, pendingAttackId, options = {}) =>
    api.post(`/game/combat/${sessionId}/damage-roll`, {
      pending_attack_id: pendingAttackId,
      ...(options.non_lethal ? { non_lethal: true } : {}),
    }),
  aiTurn:       (sessionId, expectedTurnToken = null, combatId = null) =>
    api.post(
      `/game/combat/${sessionId}/ai-turn`,
      expectedTurnToken ? { expected_turn_token: expectedTurnToken, ...(combatId ? { combat_id: combatId } : {}) } : undefined,
    ),
  endCombat:    (sessionId, body) => api.post(`/game/combat/${sessionId}/end`, body),
  recoverThrownWeapons: (sessionId, characterId) =>
    api.post(`/game/combat/${sessionId}/recover-thrown-weapons`, {
      character_id: characterId,
    }),
  rescueAlly: (sessionId, body) => api.post(`/game/combat/${sessionId}/action`, body),
  move:         (sessionId, entityId, toX, toY, expectedTurnToken = null, command = {}) =>
    api.post(`/game/combat/${sessionId}/move`, {
      ...command,
      entity_id: entityId,
      to_x: toX,
      to_y: toY,
      ...(expectedTurnToken ? { expected_turn_token: expectedTurnToken } : {}),
    }),
  spellConsent: (sessionId, intent) => api.post(`/game/combat/${sessionId}/spell-consent`, intent),
  castSpell: (sessionId, intent) =>
    api.post(`/game/combat/${sessionId}/spell`, {
      request_id: intent.request_id, combat_id: intent.combat_id,
      expected_turn_token: intent.expected_turn_token, caster_id: intent.caster_id,
      spell_name: intent.spell_name, spell_level: intent.spell_level,
      target_id: intent.target_id || null, target_ids: intent.target_ids || [],
      ...(intent.aoe_center != null ? { aoe_center: intent.aoe_center } : {}),
      ...(intent.illusion_placement ? { illusion_placement: intent.illusion_placement } : {}),
      ...(intent.disguise_cast ? { disguise_cast: intent.disguise_cast } : {}),
      ...(intent.spell_resource ? { spell_resource: intent.spell_resource } : {}),
      ...(typeof intent.area_include_origin === 'boolean' ? { area_include_origin: intent.area_include_origin } : {}),
      ...(typeof intent.area_face_offset_ft === 'number' ? { area_face_offset_ft: intent.area_face_offset_ft } : {}),
      ...(intent.destination != null ? { destination: intent.destination } : {}),
      ...(intent.metamagic ? { metamagic: intent.metamagic } : {}),
      ...(intent.spell_damage_type ? { spell_damage_type: intent.spell_damage_type } : {}),
      use_bardic_inspiration: Boolean(intent.use_bardic_inspiration),
      bardic_target_id: intent.bardic_target_id || null,
    }),
  spellRoll: (sessionId, intent) =>
    api.post(`/game/combat/${sessionId}/spell-roll`, {
      request_id: intent.request_id, combat_id: intent.combat_id,
      expected_turn_token: intent.expected_turn_token, caster_id: intent.caster_id,
      spell_name: intent.spell_name, spell_level: intent.spell_level,
      target_id: intent.target_id || null, target_ids: intent.target_ids || [],
      ...(intent.aoe_center != null ? { aoe_center: intent.aoe_center } : {}),
      ...(intent.illusion_placement ? { illusion_placement: intent.illusion_placement } : {}),
      ...(intent.disguise_cast ? { disguise_cast: intent.disguise_cast } : {}),
      ...(intent.spell_resource ? { spell_resource: intent.spell_resource } : {}),
      ...(typeof intent.area_include_origin === 'boolean' ? { area_include_origin: intent.area_include_origin } : {}),
      ...(typeof intent.area_face_offset_ft === 'number' ? { area_face_offset_ft: intent.area_face_offset_ft } : {}),
      ...(intent.destination != null ? { destination: intent.destination } : {}),
      ...(intent.metamagic ? { metamagic: intent.metamagic } : {}),
      ...(intent.spell_damage_type ? { spell_damage_type: intent.spell_damage_type } : {}),
      ...(intent.ray_targeting ? { ray_targeting: intent.ray_targeting } : {}),
    }),
  spellConfirm: (sessionId, pendingSpellId, options = {}) =>
    api.post(`/game/combat/${sessionId}/spell-confirm`, {
      pending_spell_id: pendingSpellId,
      ...(options.useBardicInspiration ? { use_bardic_inspiration: true } : {}),
      ...(options.bardicTargetId != null ? { bardic_target_id: options.bardicTargetId } : {}),
      ...(options.completionTargetIds ? { completion_target_ids: [...options.completionTargetIds] } : {}),
      ...(options.completionAoeCenter ? { completion_aoe_center: options.completionAoeCenter } : {}),
      ...(options.completionDestination ? { completion_destination: options.completionDestination } : {}),
      ...(options.completionAoeDirection ? { completion_aoe_direction: options.completionAoeDirection } : {}),
      ...(typeof options.completionAreaIncludeOrigin === 'boolean' ? { completion_area_include_origin: options.completionAreaIncludeOrigin } : {}),
      ...(typeof options.completionAreaFaceOffsetFt === 'number' ? { completion_area_face_offset_ft: options.completionAreaFaceOffsetFt } : {}),
    }),
  endConcentration: (sessionId, characterId, intent = {}) =>
    api.post(`/game/combat/${sessionId}/concentration/end`, {
      ...intent,
      character_id: characterId,
    }),
  addCondition: (sessionId, entityId, condition, isEnemy = false, rounds = null, intent = {}) =>
    api.post(`/game/combat/${sessionId}/condition/add`, {
      ...intent,
      entity_id: entityId, condition, is_enemy: isEnemy,
      ...(rounds != null ? { rounds } : {}),
    }),
  removeCondition: (sessionId, entityId, condition, isEnemy = false, intent = {}) =>
    api.post(`/game/combat/${sessionId}/condition/remove`, { ...intent, entity_id: entityId, condition, is_enemy: isEnemy }),
  deathSave: (sessionId, intent) =>
    api.post(`/game/combat/${sessionId}/death-save`, {
      character_id: intent.character_id, combat_id: intent.combat_id,
      expected_turn_token: intent.expected_turn_token,
      use_bardic_inspiration: Boolean(intent.use_bardic_inspiration),
    }),
  endTurn: (sessionId, expectedTurnToken, options) =>
    api.post(`/game/combat/${sessionId}/end-turn`, {
      expected_turn_token: expectedTurnToken,
      combat_id: options.combatId, request_id: options.requestId,
      use_bardic_inspiration: Boolean(options.useBardicInspiration),
    }),
  delayTurn: (sessionId, expectedTurnToken, afterEntityId, context) =>
    api.post(`/game/combat/${sessionId}/delay-turn`, {
      expected_turn_token: expectedTurnToken,
      combat_id: context.combatId, request_id: context.requestId,
      after_entity_id: afterEntityId || null,
    }),

  // 神圣斩击 (Paladin Divine Smite)
  smite: (sessionId, intent) =>
    api.post(`/game/combat/${sessionId}/smite`, {
      character_id: intent.character_id, combat_id: intent.combat_id,
      expected_turn_token: intent.expected_turn_token,
      pending_smite_id: intent.pending_smite_id,
      decline: Boolean(intent.decline), slot_level: intent.slot_level ?? null,
    }),

  // 职业特性 (Class Features)
  classFeature: (sessionId, featureName, params = {}) =>
    api.post(`/game/combat/${sessionId}/class-feature`, {
      feature_name: featureName,
      ...params,
    }),

  // 战技 (Battle Master Maneuvers)
  readyAction: (sessionId, entityId, targetId, options = {}) =>
    api.post(`/game/combat/${sessionId}/ready-action`, {
      entity_id: entityId, target_id: targetId, action_type: options.actionType || 'attack',
      trigger: options.trigger || 'target_moves', expected_turn_token: options.expectedTurnToken,
      ...(options.triggerMatch ? { trigger_match: options.triggerMatch } : {}),
      ...(options.triggerSquare ? { trigger_square: options.triggerSquare } : {}),
      ...(options.conditionText ? { condition_text: options.conditionText } : {}),
      ...(options.moveToX != null ? { move_to_x: options.moveToX, move_to_y: options.moveToY } : {}),
      ...(options.spellName ? { spell_name: options.spellName, spell_level: options.spellLevel || 0 } : {}),
      ...(options.spellTargetId ? { spell_target_id: options.spellTargetId } : {}),
      ...(options.illusionPlacement ? { illusion_placement: options.illusionPlacement } : {}),
      ...(options.disguiseCast ? { disguise_cast: options.disguiseCast } : {}),
      ...(options.spellResource ? { spell_resource: options.spellResource } : {}),
      ...(options.aoeCenter ? { aoe_center: options.aoeCenter } : {}),
      ...(options.aoeDirection ? { aoe_direction: options.aoeDirection } : {}),
      ...(typeof options.areaIncludeOrigin === 'boolean' ? { area_include_origin: options.areaIncludeOrigin } : {}),
      ...(typeof options.areaFaceOffsetFt === 'number' ? { area_face_offset_ft: options.areaFaceOffsetFt } : {}),
      ...(options.rayTargeting ? { ray_targeting: options.rayTargeting } : {}),
      ...(options.spellDamageType ? { spell_damage_type: options.spellDamageType } : {}),
      ...(options.metamagic ? { metamagic: options.metamagic } : {}),
      ...(options.isRanged != null ? { is_ranged: options.isRanged } : {}),
      ...(options.attackManeuver ? { attack_maneuver: options.attackManeuver } : {}),
      ...(options.requestId ? { request_id: options.requestId } : {}),
      ...(options.combatId ? { combat_id: options.combatId } : {}),
      ...(options.evasiveFootwork != null ? { evasive_footwork: options.evasiveFootwork } : {}),
    }),
  maneuver: (sessionId, maneuverName, targetId, intent = {}) =>
    api.post(`/game/combat/${sessionId}/maneuver`, {
      ...intent,
      maneuver_name: maneuverName,
      target_id: targetId,
    }),

  // 反应 (Reaction)
  useReaction: (sessionId, reactionType, targetId = null, characterId = null, options = {}) => {
    const absorbElementsSource = reactionType === 'absorb_elements'
      ? selectedReactionFeatSource(options.absorbElementsSource) : null
    const featherFallSource = reactionType === 'feather_fall'
      ? selectedReactionFeatSource(options.featherFallSource) : null
    const hasSlot = reactionFeatUsesSlot(absorbElementsSource ?? featherFallSource) && reactionType !== 'decline' && options.spellSlotLevel != null
    return api.post(`/game/combat/${sessionId}/reaction`, {
      reaction_type: reactionType,
      ...(options.automaticReaction === true ? { automatic_reaction: true } : {}),
      ...(targetId ? { target_id: targetId } : {}),
      ...(characterId ? { character_id: characterId } : {}),
      ...(options.pendingReactionId ? { pending_reaction_id: options.pendingReactionId, combat_id: options.combatId } : {}),
      ...(options.pendingSpellId ? { pending_spell_id: options.pendingSpellId } : {}),
      ...(hasSlot ? { spell_slot_level: options.spellSlotLevel } : {}),
      ...(absorbElementsSource ? { absorb_elements_source: absorbElementsSource } : {}),
      ...(reactionType === 'absorb_elements' && options.absorbElementsDamageType
        ? { absorb_elements_damage_type: options.absorbElementsDamageType } : {}),
      ...spellReactionMetamagic(reactionType, options),
      ...(options.rebukeSource ? { rebuke_source: options.rebukeSource } : {}),
      ...(options.shieldSource ? { shield_source: options.shieldSource } : {}),
      ...(featherFallSource ? { feather_fall_source: featherFallSource } : {}),
      ...(options.readySpellTargetIds ? { ready_spell_target_ids: [...options.readySpellTargetIds] } : {}),
      ...(options.featherFallTargetIds ? { feather_fall_target_ids: [...options.featherFallTargetIds] } : {}),
      ...(options.attackManeuver != null ? { attack_maneuver: options.attackManeuver } : {}),
      ...(options.indomitableDie ? { indomitable_die: options.indomitableDie } : {}),
      ...(options.gwfDice ? { gwf_dice: options.gwfDice } : {}),
      ...(options.maneuverDistanceFt != null ? { maneuver_distance_ft: options.maneuverDistanceFt } : {}),
      ...(options.maneuverItemKey ? { maneuver_item_key: options.maneuverItemKey } : {}),
      ...(options.maneuverMovePath != null ? { maneuver_move_path: options.maneuverMovePath } : {}),
      ...(options.maneuverStandUp != null ? { maneuver_stand_up: options.maneuverStandUp } : {}),
      ...(options.evasiveFootwork != null ? { evasive_footwork: options.evasiveFootwork } : {}),
    })
  },

  previewReactionMove: (sessionId, body) => api.post(`/game/combat/${sessionId}/reaction-move-preview`, body),

  // 擒抱/推撞 (Grapple/Shove)
  useLegendaryAction: (sessionId, actorId, actionId = null, targetId = null, context = {}) => {
    const targetIds = Array.isArray(targetId) ? targetId.filter(Boolean) : []
    return api.post(`/game/combat/${sessionId}/legendary-action`, {
      ...context,
      actor_id: actorId,
      ...(actionId ? { action_id: actionId } : {}),
      ...(targetIds.length ? { target_ids: targetIds } : {}),
      ...(!targetIds.length && targetId ? { target_id: targetId } : {}),
    })
  },
  skipLegendaryAction: (sessionId, context) =>
    api.post(`/game/combat/${sessionId}/legendary-action/skip`, context),
  useLairAction: (sessionId, sourceId, actionId = null, targetId = null, context = {}) => {
    const targetIds = Array.isArray(targetId) ? targetId.filter(Boolean) : []
    return api.post(`/game/combat/${sessionId}/lair-action`, {
      ...context,
      ...(sourceId ? { source_id: sourceId } : {}),
      ...(actionId ? { action_id: actionId } : {}),
      ...(targetIds.length ? { target_ids: targetIds } : {}),
      ...(!targetIds.length && targetId ? { target_id: targetId } : {}),
    })
  },
  skipLairAction: (sessionId, context) =>
    api.post(`/game/combat/${sessionId}/lair-action/skip`, context),

  grappleShove: (sessionId, payload) =>
    api.post(`/game/combat/${sessionId}/grapple-shove`, payload),
  grappleEscape: (sessionId, payload) =>
    api.post(`/game/combat/${sessionId}/grapple-escape`, payload),

  // 法术列表
  getSpells:         () => api.get('/game/spells'),
  getSpellsByClass:  (cls) => api.get(`/game/spells/class/${cls}`),

  /**
   * v0.10 新增：技能栏（基于职业 / 等级 / 法术位 / 资源动态生成）
   * @param {string} sessionId
   * @param {string=} entityId
   * @returns {Promise<SkillBarResponse>}
   */
  getSkillBar: (sessionId, entityId) =>
    api.get(`/game/combat/${sessionId}/skill-bar`, entityId ? { params: { entity_id: entityId } } : undefined),
  predict: (sessionId, attackerId, targetId, actionKey = 'atk', isRanged = false, weaponName = null) =>
    api.post(`/game/combat/${sessionId}/predict`, {
      attacker_id: attackerId,
      target_id: targetId,
      action_key: actionKey,
      is_ranged: isRanged,
      weapon_name: weaponName,
    }),
  inspectEnemy: (sessionId, payload) =>
    api.post(`/game/combat/${sessionId}/inspect`, payload),
}

// ── 多人联机房间 ─────────────────────────────────────────
export const roomsApi = {
  create:     (moduleId, saveName, maxPlayers = 4, dmStyle = 'classic', rules) =>
    api.post('/game/rooms/create', { module_id: moduleId, save_name: saveName, max_players: maxPlayers, dm_style: dmStyle, ...(rules ? { rules } : {}) }),
  join:       (roomCode) =>
    api.post('/game/rooms/join', { room_code: roomCode }),
  leave:      (sessionId) => api.post(`/game/rooms/${sessionId}/leave`),
  start:      (sessionId) => api.post(`/game/rooms/${sessionId}/start`),
  setStartReady: (sessionId, ready) =>
    api.post(`/game/rooms/${sessionId}/start-ready`, { ready }),
  kick:       (sessionId, userId) =>
    api.post(`/game/rooms/${sessionId}/kick`, { user_id: userId }),
  transfer:   (sessionId, newHostUserId) =>
    api.post(`/game/rooms/${sessionId}/transfer`, { new_host_user_id: newHostUserId }),
  claimChar:  (sessionId, characterId) =>
    api.post(`/game/rooms/${sessionId}/claim-character`, { character_id: characterId }),
  fillAi:     (sessionId) => api.post(`/game/rooms/${sessionId}/fill-ai`),
  joinGroup:  (sessionId, groupId, groupName = null, location = null) =>
    api.post(`/game/rooms/${sessionId}/groups/join`, {
      group_id: groupId,
      group_name: groupName,
      location,
    }),
  submitGroupAction: (sessionId, groupId, actionText) =>
    api.post(`/game/rooms/${sessionId}/groups/actions`, {
      group_id: groupId,
      action_text: actionText,
    }),
  clearGroupActions: (sessionId, groupId) =>
    api.post(`/game/rooms/${sessionId}/groups/actions/clear`, { group_id: groupId }),
  setGroupReadiness: (sessionId, groupId, status) =>
    api.post(`/game/rooms/${sessionId}/groups/readiness`, { group_id: groupId, status }),
  focusGroup: (sessionId, groupId) =>
    api.post(`/game/rooms/${sessionId}/groups/focus`, { group_id: groupId }),
  get:        (sessionId) => api.get(`/game/rooms/${sessionId}`, { timeout: 15000 }),
  characterSetup: (sessionId) => api.get(`/game/rooms/${sessionId}/character-setup`),
  members:    (sessionId) => api.get(`/game/rooms/${sessionId}/members`),
}

// ── 角色额外操作 ─────────────────────────────────────────
Object.assign(charactersApi, {
  pendingCommand: characterCommands.pending,
  restorePendingCommand: characterCommands.restorePending,
  secondWind: charId => characterCommands.run(charId, 'post', 'second-wind', {}),
  observationOptions: charId => api.get(`/characters/${charId}/know-your-enemy`),
  knowYourEnemy: (charId, params) => characterCommands.run(charId, 'post', 'know-your-enemy', params),
  bindWeapon: (charId, params) => characterCommands.run(charId, 'post', 'weapon-bond', params),
  recallWeapon: (charId, weaponId) => characterCommands.run(charId, 'post', 'recall-weapon', { weapon_id: weaponId }),
  changeHeldItem: (charId, params) => characterCommands.run(charId, 'post', 'held-item', params),
  changeHolySymbol: (charId, params) => characterCommands.run(charId, 'post', 'holy-symbol', params),
  changeWeaponGrip: (charId, params) => characterCommands.run(charId, 'post', 'weapon-grip', params),
  pickupGroundItem: (charId, params) => characterCommands.run(charId, 'post', 'ground-item', params),
  recoverCommand: characterCommands.recover,
  cancelActivity: characterCommands.cancelActivity,
  updateEquipment: (charId, equipment) =>
    api.patch(`/characters/${charId}/equipment-bulk`, { equipment }),
  equipItem: (charId, itemName, itemCategory, equip = true) =>
    characterCommands.run(charId, 'patch', 'equipment', {
      item_name: itemName,
      item_category: itemCategory,
      equip,
    }),
  getShopInventory: (characterId = null) =>
    api.get('/characters/shop/inventory', characterId ? { params: { character_id: characterId } } : undefined),
  buyItem: (charId, itemName, itemCategory, quantity = 1) =>
    characterCommands.run(charId, 'post', 'shop/buy', {
      item_name: itemName,
      item_category: itemCategory,
      quantity,
    }),
  sellItem: (charId, itemName, itemCategory, itemIndex = 0) =>
    characterCommands.run(charId, 'post', 'shop/sell', {
      item_name: itemName,
      item_category: itemCategory,
      item_index: itemIndex,
    }),
  transferItem: (charId, targetCharacterId, itemName, itemCategory, itemIndex = 0) =>
    characterCommands.run(charId, 'post', 'transfer-item', {
      target_character_id: targetCharacterId,
      item_name: itemName,
      item_category: itemCategory,
      item_index: itemIndex,
    }),
  useItem: (charId, itemName, options = {}) =>
    characterCommands.run(charId, 'post', 'use-item', { item_name: itemName, ...options }),
  levelUp: (charId, choices = {}) =>
    characterCommands.run(charId, 'post', 'level-up', choices),
  updateGold: (charId, amount, reason = '') =>
    api.patch(`/characters/${charId}/gold`, { amount, reason }),
  updateExhaustion: (charId, change = 1) =>
    api.patch(`/characters/${charId}/exhaustion`, { change }),
  updateAmmo: (charId, weaponName, change = -1) =>
    api.patch(`/characters/${charId}/ammo`, { weapon_name: weaponName, change }),
})
