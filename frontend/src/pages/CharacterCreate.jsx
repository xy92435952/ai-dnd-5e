import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { modulesApi, charactersApi, gameApi, roomsApi } from '../api/client'
import { useGameStore } from '../store/gameStore'
import EntityMedallion from '../components/EntityMedallion'
import { defaultPortrait } from '../utils/characterArt'
import { creationStepIssues, recommendedStandardArray } from '../utils/characterCreateGuidance'
import '../styles/ui-completion.css'
import '../styles/session-chronicle.css'
import starterCharacters from '../data/starterCharacters.json'
import SoulMirrorQuickBuilder from '../components/character-create/SoulMirrorQuickBuilder'
import LegendForge from '../components/LegendForge'
import {
  CharacterCreateInfoModal as InfoModal,
} from '../components/character-create/CharacterCreateShared'
import CharacterCreateStepBasics from '../components/character-create/CharacterCreateStepBasics'
import CharacterCreateStepAbilities from '../components/character-create/CharacterCreateStepAbilities'
import CharacterCreateStepSkills from '../components/character-create/CharacterCreateStepSkills'
import CharacterCreateStepEquipment from '../components/character-create/CharacterCreateStepEquipment'
import CharacterCreateStepSpells from '../components/character-create/CharacterCreateStepSpells'
import CharacterCreateStepFeats from '../components/character-create/CharacterCreateStepFeats'
import CharacterCreateStepParty from '../components/character-create/CharacterCreateStepParty'
import RulesPanel from '../components/RulesPanel'
import { defaultRulesProfile } from '../data/rulesProfile'
import { filterFeatSpellSources } from '../utils/spellSources'
import { artificerInitiateOptions } from '../utils/artificerInitiate'
import { DM_STYLES, DEFAULT_DM_STYLE, getDmStyle } from '../data/dmStyles'
import {
  SCORE_COSTS,
  buildCharacterCreateModel,
  normalizeCharacterOptions,
  pruneUnavailableChoices,
} from '../utils/characterCreate'

// ── 主组件 ────────────────────────────────────────────────
export default function CharacterCreate() {
  const { moduleId } = useParams()
  const navigate     = useNavigate()
  const [searchParams] = useSearchParams()
  // 多人模式：URL 含 ?roomSession=xxx 表示是从 Room 页进来的
  const roomSessionId = searchParams.get('roomSession') || null
  const isMultiplayerCreate = !!roomSessionId
  const { playerCharacter, setPlayerCharacter, setCompanions, setSelectedModule } = useGameStore()

  const [module,  setModule]  = useState(null)
  const [options, setOptions] = useState({
    races:[], classes:[], backgrounds:[], alignments:[],
    racial_bonuses:{}, class_skill_choices:{}, class_save_proficiencies:{}, all_skills:[],
    class_cantrips:{}, class_spells:{}, starting_cantrips_count:{}, starting_spells_count:{},
    spellcaster_classes:[],
  })
  const [veterans, setVeterans] = useState([])
  const [veteranId, setVeteranId] = useState('')
  const veteran = veterans.find(candidate => candidate.id === veteranId)

  useEffect(() => {
    if (!charactersApi.veterans) return
    const controller = new AbortController()
    charactersApi.veterans(controller.signal).then(rows => {
      if (!controller.signal.aborted) setVeterans(rows.filter(row => row.chronicle_legacy?.length))
    }).catch(() => {})
    return () => controller.abort()
  }, [])

  const [step, setStep] = useState(1)
  const stepPanelRef = useRef(null)
  const previousStepRef = useRef(step)
  useEffect(() => {
    if (previousStepRef.current === step) return
    previousStepRef.current = step
    stepPanelRef.current?.focus({ preventScroll: true })
    stepPanelRef.current?.scrollIntoView?.({ block: 'start' })
  }, [step])

  const [form, setForm] = useState({
    gender: 'unspecified', gender_label: '', portrait: defaultPortrait(),
    name:'', race:'', char_class:'', subclass:'', level:1,
    background:'', alignment:'中立善良',
    multiclassEnabled:false, multiclass_class:'', multiclass_level:1,
  })
  const [scoreMethod,      setScoreMethod]      = useState('pointbuy')
  const [scores,           setScores]           = useState({ str:8,dex:8,con:8,int:8,wis:8,cha:8 })
  const [standardAssigned, setStandardAssigned] = useState({})
  const [chosenSkills,     setChosenSkills]     = useState([])
  const [chosenCantrips,   setChosenCantrips]   = useState([])
  const [chosenSpells,     setChosenSpells]     = useState([])

  // Phase 12 新增
  const [fightingStyle,   setFightingStyle]   = useState('')
  const [equipChoice,     setEquipChoice]     = useState(0)
  const [bonusLanguages,  setBonusLanguages]  = useState([])
  const [chosenFeats,     setChosenFeats]     = useState([])   // [{name:"Alert"}, ...]

  // 角色叙事字段（全部可选）
  // 价值：玩家断线被 AI 托管时，DM 据此代演不出戏；多人聊天时队友也按 personality 反应
  const [narrative, setNarrative] = useState({
    personality:        '',
    backstory:          '',
    speech_style:       '',
    combat_preference:  '',
    catchphrase:        '',
  })

  const [partySize,       setPartySize]       = useState(4)
  const [companions,      setLocalCompanions] = useState([])
  const [dmStyle,         setDmStyle]         = useState(DEFAULT_DM_STYLE)
  const [rules, setRules] = useState(defaultRulesProfile)
  const [generatingParty, setGeneratingParty] = useState(false)
  const generatingPartyRef = useRef(false)
  const [savedCharId,     setSavedCharId]     = useState(null)
  const [activePresetId,  setActivePresetId]  = useState(null)
  const [saving,          setSaving]          = useState(false)
  const [appearanceBusy, setAppearanceBusy] = useState(false)
  const [error,           setError]           = useState('')
  // 传奇铸造仪式：创建完成"开始冒险"时弹出 → 4.2s 后 navigate
  const [forgeOpen,       setForgeOpen]       = useState(false)
  const [forgeTargetPath, setForgeTargetPath] = useState(null)

  const [modal, setModal] = useState({ type:'', itemKey:'' })
  const openModal  = (type, itemKey) => setModal({ type, itemKey })
  const closeModal = () => setModal({ type:'', itemKey:'' })

  const loadRequestRef = useRef(0)
  const loadData = useCallback(async () => {
    const request = ++loadRequestRef.current
    setModule(null)
    setError('')
    try {
      const [mod, opts] = await Promise.all([
        roomSessionId ? roomsApi.characterSetup(roomSessionId) : modulesApi.get(moduleId),
        charactersApi.options(),
      ])
      if (request !== loadRequestRef.current) return
      if (mod.id !== moduleId) throw new Error('房间与模组不匹配，请返回重新创建角色。')
      setModule(mod)
      setSelectedModule(mod)
      setOptions(normalizeCharacterOptions(opts))
      if (roomSessionId) setRules(mod.rules || defaultRulesProfile())
      setForm(f => ({ ...f, level: mod.level_min || 1 }))
      setPartySize(Math.min(4, Math.max(1, Number(mod.recommended_party_size) || 4)))
    } catch (e) {
      if (request === loadRequestRef.current) setError(e.message || '无法加载建角信息，请重试。')
    }
  }, [moduleId, roomSessionId, setSelectedModule])

  useEffect(() => {
    loadData()
    return () => { loadRequestRef.current += 1 }
  }, [loadData])
  const appliedPresetClassRef = useRef(null)
  useEffect(() => {
    if (appliedPresetClassRef.current === form.char_class) {
      appliedPresetClassRef.current = null
      return
    }
    setChosenSkills([]); setChosenCantrips([]); setChosenSpells([])
    setEquipChoice(0); setFightingStyle('')
    setForm(f => ({ ...f, subclass:'', feature_choices: {}, artificer_tool: '',
      ...(['Artificer', '奇械师'].includes(f.char_class) ? { multiclassEnabled: false, multiclass_class: '' } : {}) }))
  }, [form.char_class])

  const model = useMemo(() => buildCharacterCreateModel({
    form,
    options,
    scoreMethod,
    scores,
    standardAssigned,
    chosenSkills,
    chosenCantrips,
    chosenSpells,
    chosenFeats,
    isMultiplayerCreate,
    rules,
  }), [
    form,
    options,
    scoreMethod,
    scores,
    standardAssigned,
    chosenSkills,
    chosenCantrips,
    chosenSpells,
    chosenFeats,
    isMultiplayerCreate,
    rules,
  ])

  const {
    classEnKey, classInfo, raceEnKey, racialBonuses,
    baseScores, finalScores, pointsLeft,
    skillConfig, saveProfs, isSpellcaster, cantripCount, spellCount,
    availableCantrips, availableSpells, hasFightingStyle, needsASI,
    asiLevels, asiCount, featStep, partyStep, styleStep,
    multiclassEnKey,
    multiReqs, multiReqMet, step1Valid, step2Valid, step3Valid, step4Valid, stepFeatValid,
    showSubclass, subclassOptions, steps: STEPS,
  } = model
  const stepIssues = creationStepIssues({ form, model, chosenSkills, chosenCantrips, chosenSpells })
  const currentIssues = stepIssues[step] || []
  const incompleteSteps = Object.entries(stepIssues).filter(([, issues]) => issues.length)
  const recommendation = recommendedStandardArray(classEnKey)
  const applyRecommendedAbilities = () => {
    if (!recommendation) return
    setScoreMethod('standard')
    setStandardAssigned(recommendation)
  }
  useEffect(() => {
    setChosenCantrips((prev) => {
      const next = pruneUnavailableChoices(prev, availableCantrips, cantripCount)
      return next.length === prev.length && next.every((item, index) => item === prev[index]) ? prev : next
    })
  }, [availableCantrips, cantripCount])

  useEffect(() => {
    setChosenSpells((prev) => {
      const next = pruneUnavailableChoices(prev, availableSpells, model.initialPreparation ? Infinity : spellCount)
      return next.length === prev.length && next.every((item, index) => item === prev[index]) ? prev : next
    })
  }, [availableSpells, spellCount, model.initialPreparation])

  const quickProgress = useRef(null)
  const applyDraft = ({ character_request: hero, preview }) => {
    appliedPresetClassRef.current = form.char_class !== hero.char_class ? hero.char_class : null
    setForm({ ...hero, miniature: form.miniature ?? hero.miniature, subclass: hero.subclass || '', gender_label: hero.gender_label || '',
      multiclassEnabled: false, multiclass_class: '', multiclass_level: 1 })
    setScoreMethod('standard')
    setStandardAssigned(preview.standard_assignment)
    setChosenSkills(hero.proficient_skills)
    setChosenCantrips(hero.cantrips)
    setChosenSpells(hero.prepared_spells ?? hero.known_spells)
    setEquipChoice(hero.equipment_choice)
    setFightingStyle(hero.fighting_style || '')
    setBonusLanguages(hero.bonus_languages)
    setChosenFeats(hero.feats)
    setNarrative({ personality: hero.personality, backstory: hero.backstory, speech_style: hero.speech_style,
      combat_preference: hero.combat_preference, catchphrase: hero.catchphrase })
    setRules(previous => ({ ...previous, spell_sources: hero.spell_sources }))
    setActivePresetId(null)
    setError('')
  }

  const applyStarter = preset => {
    const character = preset.character
    const cls = options.classes.find(value => value === character.char_class || value === preset.class_zh)
    const race = options.races.find(value => value === 'Human' || value === '人类')
    const background = options.backgrounds.find(value => value === character.background || value === preset.background_zh)
    if (!cls || !race || !background) { setError('当前模组不支持此预设，请自行创建角色。'); return }
    appliedPresetClassRef.current = form.char_class !== cls ? cls : null
    setForm({ ...character, miniature: form.miniature ?? character.miniature, char_class: cls, race, background, subclass: character.subclass || '',
      gender_label: '', portrait: defaultPortrait(), multiclassEnabled: false, multiclass_class: '', multiclass_level: 1 })
    setScoreMethod('standard')
    setStandardAssigned(Object.fromEntries(Object.entries(character.ability_scores).map(([key, value]) => [key, [15, 14, 13, 12, 10, 8].indexOf(value)])))
    setChosenSkills([...character.proficient_skills])
    setChosenCantrips([...character.cantrips])
    setChosenSpells([...character.known_spells])
    setEquipChoice(character.equipment_choice)
    setFightingStyle(character.fighting_style || '')
    setBonusLanguages([...character.bonus_languages])
    setChosenFeats([])
    setNarrative({ personality: character.personality, backstory: character.backstory,
      speech_style: character.speech_style, combat_preference: character.combat_preference, catchphrase: '' })
    setActivePresetId(preset.id)
    setError('')
  }

  const adjustScore = (ab, delta) => {
    const cur = scores[ab], next = cur + delta
    if (next < 8 || next > 15) return
    if (delta > 0 && (SCORE_COSTS[next]-SCORE_COSTS[cur]) > pointsLeft) return
    setScores(s => ({ ...s, [ab]: next }))
  }
  const assignStandard = (ab, idx) => {
    if (Object.entries(standardAssigned).some(([a,i]) => a!==ab && i===idx)) return
    setStandardAssigned(previous => {
      const next = { ...previous }
      if (next[ab] === idx) delete next[ab]
      else next[ab] = idx
      return next
    })
  }

  const toggleSkill   = sk => setChosenSkills(p   => p.includes(sk) ? p.filter(x=>x!==sk) : p.length>=skillConfig.count ? p : [...p,sk])
  const toggleCantrip = nm => setChosenCantrips(p  => p.includes(nm) ? p.filter(x=>x!==nm) : p.length>=cantripCount ? p : [...p,nm])
  const toggleSpell   = nm => setChosenSpells(p    => p.includes(nm) ? p.filter(x=>x!==nm) : p.length>=spellCount   ? p : [...p,nm])

  // ── 物品中文名查找 ─────────────────────────────────────
  const getItemZh = (name) => {
    const w = options.weapons?.[name]
    if (w?.zh) return w.zh
    const a = options.armor?.[name]
    if (a?.zh) return a.zh
    return name
  }

  // ── 保存角色 ───────────────────────────────────────────
  const handleSaveAndContinue = async () => {
    setSaving(true); setError('')
    try {
      const multiclassInfo = form.multiclassEnabled && form.multiclass_class
        ? { char_class: form.multiclass_class, level: form.multiclass_level } : null
      // 叙事字段：空串发 null 让后端识别"未填"
      const narrativePayload = {
        personality:       narrative.personality.trim()       || null,
        backstory:         narrative.backstory.trim()         || null,
        speech_style:      narrative.speech_style.trim()      || null,
        combat_preference: narrative.combat_preference.trim() || null,
        catchphrase:       narrative.catchphrase.trim()       || null,
      }
      const char = await charactersApi.create({
        module_id:         moduleId,
        ...(veteran ? { inherit_from_character_id: veteran.id } : {}),
        ...(roomSessionId ? { room_session_id: roomSessionId } : {}),
        spell_sources: rules.spell_sources,
        name:              form.name,
        gender:            form.gender,
        gender_label:      form.gender_label,
        appearance_description: form.appearance_description || '',
        portrait:          form.portrait,
        ...(form.miniature ? { miniature: form.miniature } : {}),
        race:              form.race,
        char_class:        form.char_class,
        subclass:          form.subclass || null,
        ...(model.maneuverPlan.active ? { maneuver_choices: model.maneuverPlan.selected } : {}),
        ...(model.metamagicPlan.capacity ? { metamagic_choices: model.metamagicPlan.selected } : {}),
        feature_choices:   Object.fromEntries(Object.entries(form.feature_choices || {}).filter(([key]) =>
          (options.subclass_feature_choices?.[model.classEnKey]?.[form.subclass]?.[key]?.level || 99) <= form.level)),
        level:             form.level,
        background:        form.background || null,
        alignment:         form.alignment,
        ability_scores:    baseScores,
        proficient_skills: chosenSkills,
        ...(model.initialPreparation ? { prepared_spells: chosenSpells, artificer_tool: form.artificer_tool }
          : { known_spells: chosenSpells }),
        unrestricted_spells: model.unrestrictedSpells,
        cantrips:          chosenCantrips,
        ...(model.racialCantripPlan.active ? { racial_cantrip: model.racialCantripPlan.selected } : {}),
        ...(model.tomePlan.active && model.tomePlan.selected !== null ? { tome_cantrips: model.tomePlan.selected } : {}),
        ...(model.secretsPlan.active ? { magical_secrets:model.secretsPlan.selected } : {}),
        ...(model.illusionPlan.selected ? { illusion_cantrip: model.illusionPlan.selected } : {}),
        multiclass_info:   multiclassInfo,
        fighting_style:    fightingStyle || null,
        equipment_choice:  equipChoice,
        bonus_languages:   bonusLanguages,
        feats:             chosenFeats,
        ...narrativePayload,
      })
      setSavedCharId(char.id)
      setPlayerCharacter(char)

      if (isMultiplayerCreate) {
        // 多人模式：角色创建完 → 认领到房间 → 返回房间页
        try {
          await roomsApi.claimChar(roomSessionId, char.id)
        } catch (e) {
          // 认领失败：保持在创角页并报错，避免用户回到房间看到"还需创建角色"
          setError(`角色认领失败：${e?.message || '未知错误'}。角色已保存，请重试或联系管理员。`)
          return
        }
        navigate(`/room/${roomSessionId}`)
        return
      }

      // Choose party composition before requesting any AI companions.
      setLocalCompanions([])
      setCompanions([])
      setStep(partyStep)
    } catch (e) { setError(e.message) }
    finally { setSaving(false) }
  }

  const generatePartyFor = async id => {
    const result = await charactersApi.generateParty({
      module_id: moduleId, player_character_id: id, party_size: partySize,
    })
    if (result.companions?.length !== partySize - 1) throw new Error('生成的队友数量与选择不符，请重试。')
    setLocalCompanions(result.companions)
    setCompanions(result.companions)
    return result.companions
  }

  const handleGenerateParty = async (charId) => {
    if (partySize === 1 || generatingPartyRef.current || !(charId || savedCharId)) return
    generatingPartyRef.current = true
    setGeneratingParty(true)
    setError('')
    try {
      await generatePartyFor(charId || savedCharId)
    } catch (e) { setError(`队伍生成失败: ${e.message}`) }
    finally { generatingPartyRef.current = false; setGeneratingParty(false) }
  }

  const handlePartySizeChange = (size) => {
    if (generatingPartyRef.current || ![1, 2, 3, 4].includes(size) || size === partySize) return
    setPartySize(size)
    setLocalCompanions([])
    setCompanions([])
    setError('')
  }
  const partyReady = Boolean(savedCharId) && companions.length === partySize - 1

  const openAdventure = async (id, party, name, profile) => {
    const result = await gameApi.createSession({
      module_id: moduleId, player_character_id: id, companion_ids: party.map(c => c.id),
      save_name: `${name}的冒险`, dm_style: dmStyle, rules: profile,
    })
    setForgeTargetPath(`/adventure/${result.session_id}`)
    setForgeOpen(true)
  }

  const startDraft = async draft => {
    if (saving || quickProgress.current?.busy) return
    const hero = draft.character_request
    // Keep each successful step so a failed seat claim or party request can be retried.
    if (quickProgress.current?.draft !== draft) quickProgress.current = { draft }
    const progress = quickProgress.current
    progress.busy = true
    setSaving(true)
    setError('')
    try {
      progress.character ??= await charactersApi.create(form.miniature ? { ...hero, miniature: form.miniature } : hero)
      const char = progress.character
      setPlayerCharacter(char)
      if (isMultiplayerCreate) {
        await roomsApi.claimChar(roomSessionId, char.id)
        navigate(`/room/${roomSessionId}`)
        return
      }
      if (progress.party?.length !== partySize - 1) {
        progress.party = partySize === 1 ? [] : await generatePartyFor(char.id)
      }
      setCompanions(progress.party)
      await openAdventure(char.id, progress.party, hero.name, { ...rules, spell_sources: hero.spell_sources })
      applyDraft(draft)
      setSavedCharId(char.id)
    } catch (err) {
      setSaving(false)
      throw err
    } finally {
      progress.busy = false
    }
  }

  const handleStartAdventure = async () => {
    if (!partyReady || generatingParty || saving) return
    setSaving(true)
    try {
      await openAdventure(savedCharId, companions, form.name, rules)
    } catch (e) {
      setError(e.message)
      setSaving(false)
    }
  }

  if (!module) return (
    <main className="create-loading-shell" aria-label={error ? '角色创建加载失败' : '角色创建加载中'}>
      {error ? (
        <div className="panel create-error" role="alert">
          <p className="create-error-text">{error}</p>
          <button type="button" className="btn" onClick={loadData}>重新加载</button>
          <button type="button" className="btn" onClick={() => navigate(roomSessionId ? `/room/${roomSessionId}` : '/')}>
            {roomSessionId ? '返回房间' : '返回首页'}
          </button>
        </div>
      ) : <p className="create-loading-text" role="status">加载模组信息...</p>}
    </main>
  )

  const ctx = {
    racialCantripPlan: model.racialCantripPlan,
    tomePlan: model.tomePlan,
    secretsPlan: model.secretsPlan,
    illusionPlan: model.illusionPlan,
    module,
    step,
    STEPS,
    form,
    setForm,
    appearanceBusy,
    setAppearanceBusy,
    options: {
      ...options,
      magic_initiate_spell_options: filterFeatSpellSources(options.magic_initiate_spell_options,
        options.spell_source_catalog, rules.spell_sources),
      artificer_initiate_options: artificerInitiateOptions(options.artificer_initiate_options,
        options.spell_source_catalog, rules.spell_sources),
    },
    classEnKey,
    classInfo,
    raceEnKey,
    racialBonuses,
    baseScores,
    finalScores,
    pointsLeft,
    scoreMethod,
    setScoreMethod,
    scores,
    setScores,
    standardAssigned,
    setStandardAssigned,
    adjustScore,
    assignStandard,
    skillConfig,
    saveProfs,
    isSpellcaster,
    initialPreparation: model.initialPreparation,
    cantripCount,
    spellCount,
    availableCantrips,
    availableSpells,
    thirdCaster: model.thirdCaster,
    thirdCasterDetails: model.thirdCasterDetails,
    hasFightingStyle,
    needsASI,
    asiLevels,
    asiCount,
    featStep,
    partyStep,
    styleStep,
    dmStyle,
    setDmStyle,
    multiclassEnKey,
    multiReqs,
    multiReqMet,
    step1Valid,
    step2Valid,
    step3Valid,
    step4Valid,
    stepFeatValid,
    showSubclass,
    subclassOptions,
    openModal,
    closeModal,
    narrative,
    setNarrative,
    fightingStyle,
    setFightingStyle,
    equipChoice,
    setEquipChoice,
    bonusLanguages,
    setBonusLanguages,
    chosenFeats,
    setChosenFeats,
    chosenSkills,
    setChosenSkills,
    chosenCantrips,
    setChosenCantrips,
    chosenSpells,
    setChosenSpells,
    partySize,
    setPartySize: handlePartySizeChange,
    companions,
    generatingParty,
    error,
    setStep,
    savedCharId,
    saving,
    isMultiplayerCreate,
    getItemZh,
    toggleSkill,
    toggleCantrip,
    toggleSpell,
    handleGenerateParty,
    handleStartAdventure,
    handleSaveAndContinue,
    playerCharacter,
    setLocalCompanions,
    setSavedCharId,
  }

  return (
    <main className="create-scene" aria-label="角色创建">
      <LegendForge
        open={forgeOpen}
        name={form.name}
        cls={(classEnKey || 'paladin').toLowerCase()}
        classZh={form.char_class}
        raceZh={form.race}
        onDone={() => {
          setForgeOpen(false)
          if (forgeTargetPath) navigate(forgeTargetPath)
        }}
      />
      <InfoModal type={modal.type} itemKey={modal.itemKey} onClose={closeModal} />

      {/* 顶部 · 标题 + 英雄预览卡 */}
      <header className="create-header" aria-label="角色创建概要">
        <div className="create-header-main">
          <button
            type="button"
            className="btn-ghost create-back-button"
            onClick={() => navigate('/')}
          >⬅ 返回</button>
          <div className="create-header-copy">
            <div className="eyebrow">◈ 英雄铸造 · Character Forge ◈</div>
            <div
              className="display-title create-module-title"
              title={module.name}
            >{module.name}</div>
            <p className="create-module-meta">
              推荐等级 Lv {module.level_min}-{module.level_max}
            </p>
          </div>
        </div>

        {/* 右侧实时英雄预览 */}
        {form.char_class && (
          <aside className="hero-preview" title="在第一章的「棋子铸造工坊」选择战斗棋子与涂装" aria-label={`英雄预览：${form.name || '未命名英雄'}`}>
            <EntityMedallion entity={form} size="md" />
            <div>
              <div className="name">{form.name || '未命名英雄'}</div>
              <div className="sub">{form.race || '—'} · {form.char_class || '—'} · Lv {form.level}</div>
              <div className="align">{form.alignment || ''}{form.background ? ` · ${form.background}` : ''}</div>
            </div>
          </aside>
        )}
      </header>

      {/* 步骤指示器 · 新版 */}
      <nav className="create-steps" aria-label="角色创建步骤">
        {STEPS.map((label, i) => {
          const n = i + 1
          const done = step > n
          const cur = step === n
          const canJumpBack = done && !generatingParty && !saving
          return (
            <React.Fragment key={i}>
              {canJumpBack ? (
                <button
                  type="button"
                  className="step-dot done step-dot-button"
                  onClick={() => setStep(n)}
                  title={`返回第 ${n} 步：${label}`}
                >
                  <span className="dot">✓</span>
                  <span className="lbl">{label}</span>
                </button>
              ) : (
                <div
                  className={`step-dot ${done ? 'done' : cur ? 'cur' : ''}`}
                  aria-current={cur ? 'step' : undefined}
                >
                  <div className="dot">{done ? '✓' : n}</div>
                  <div className="lbl">{label}</div>
                </div>
              )}
              {i < STEPS.length - 1 && <div className={`step-line ${done ? 'done' : ''}`} aria-hidden="true" />}
            </React.Fragment>
          )
        })}
      </nav>

      {/* 主内容 · 羊皮纸卷轴 */}
      <section className="create-scroll" aria-label="角色创建当前步骤" ref={stepPanelRef} tabIndex={-1}>
        <div className="scroll-ornament top">✦ ❧ ✦</div>

      {error && (
        <div className="panel create-error" role="alert">
          <p className="create-error-text">! {error}</p>
        </div>
      )}

      {step === 1 && !savedCharId && <SoulMirrorQuickBuilder
        key={JSON.stringify([moduleId, roomSessionId, veteranId])}
        moduleId={moduleId} roomSessionId={roomSessionId} veteranId={veteran?.id}
        autoOpen={searchParams.get('mode') === 'quick'} preferredName={form.name} gender={form.gender}
        partySize={partySize} onPartySizeChange={handlePartySizeChange} saving={saving || appearanceBusy}
        onApply={applyDraft} onStart={startDraft} />}

      {step === 1 && form.level === 1 && (
        <aside className="create-starter">
          <strong>初次冒险？采用完整的 1 级预设</strong>
          <p>包含属性、技能、装备、语言与法术。会替换当前建角内容，之后每一步都能修改。</p>
          <div className="create-starter-actions">
            {starterCharacters.map(preset => (
              <button
                type="button"
                className="btn-ghost create-starter-preset"
                data-selected={activePresetId === preset.id ? 'true' : 'false'}
                aria-pressed={activePresetId === preset.id}
                key={preset.id}
                disabled={saving || !!savedCharId}
                onClick={() => applyStarter(preset)}
              >{preset.label}</button>
            ))}
          </div>
          {activePresetId && !savedCharId && step1Valid && step2Valid && step3Valid && step4Valid && stepFeatValid && (
            <div className="create-starter-quickbar" role="status">
              <span>已载入完整 1 级预设「{form.name}」（{form.race} · {form.char_class}），可直接开团或继续向下微调。</span>
              <button
                type="button"
                className="btn-gold create-starter-quickstart"
                disabled={saving || appearanceBusy}
                onClick={handleSaveAndContinue}
              >
                {saving
                  ? (isMultiplayerCreate ? '✦ 加入房间中… ✦' : '✦ 保存角色中… ✦')
                  : (isMultiplayerCreate ? '✦ 直接使用预设加入房间 ✦' : '✦ 直接使用预设进入队伍配置 ▶ ✦')}
              </button>
            </div>
          )}
        </aside>
      )}
      {step === 2 && recommendation && <aside className="create-starter"><p>可采用偏向当前职业的标准数组，再自行调整。近战、远程等不同玩法仍可重新分配。</p><button type="button" className="btn-ghost" onClick={applyRecommendedAbilities}>采用职业推荐属性</button></aside>}
      {step === 1 && (
        <>
          <CharacterCreateStepBasics ctx={ctx} />
          {veterans.length > 0 && <div className="panel-ornate character-legacy-panel">
            <label className="character-legacy-select">传承老兵印记
              <select value={veteranId} onChange={event => setVeteranId(event.target.value)}>
                <option value="">不继承</option>
                {veterans.map(candidate => <option key={candidate.id} value={candidate.id}>
                  {candidate.name} · {candidate.chronicle_legacy.at(-1).title}
                </option>)}
              </select>
            </label>
            {veteran && (
              <button className="btn-ghost" type="button" onClick={() => setForm(previous => ({
                ...previous, name: veteran.name,
                background: options.backgrounds.includes(veteran.background) ? veteran.background : previous.background,
              }))}>沿用老兵姓名与可用背景</button>
            )}
          </div>}
        </>
      )}
      {step === 1 && <RulesPanel rules={rules} onChange={isMultiplayerCreate || savedCharId ? undefined : setRules} />}
      {step === 2 && <CharacterCreateStepAbilities ctx={ctx} />}
      {step === 3 && <CharacterCreateStepSkills ctx={ctx} />}
      {step === 4 && <CharacterCreateStepEquipment ctx={ctx} />}
      {step === model.spellStep && <CharacterCreateStepSpells ctx={ctx} />}
      {step === featStep && needsASI && <CharacterCreateStepFeats ctx={ctx} />}
      {step === partyStep && <CharacterCreateStepParty ctx={ctx} />}

      {step === styleStep && !isMultiplayerCreate && (
        <div className="step-pane">
          <RulesPanel rules={rules} onChange={setRules} sourcesReadOnly />
          <div className="step-title">✦ 选择你的 DM 风格 ✦</div>
          <div className="step-sub">
            这个选择会在冒险创建时锁定，之后不能更改。它会影响叙事语气、节奏、选项设计和队友反应。
          </div>

          <div className="create-dm-style-grid" role="list" aria-label="DM 风格选项">
            {DM_STYLES.map(style => {
              const selected = dmStyle === style.key
              return (
                <div key={style.key} role="listitem" className="create-dm-style-item">
                  <button
                    type="button"
                    onClick={() => setDmStyle(style.key)}
                    className="panel create-dm-style-card"
                    aria-pressed={selected}
                    data-selected={selected ? 'true' : 'false'}
                    data-style-key={style.key}
                  >
                    <span className="create-dm-style-label">{style.label}</span>
                    <span className="create-dm-style-copy">{style.summary}</span>
                  </button>
                </div>
              )
            })}
          </div>

          <div
            className="create-dm-style-current"
            role="status"
            data-style-key={getDmStyle(dmStyle).key}
          >
            当前选择：<span className="create-dm-style-current-label">{getDmStyle(dmStyle).label}</span>
            <span className="create-dm-style-current-copy">{getDmStyle(dmStyle).summary}</span>
          </div>
        </div>
      )}

        {currentIssues.length > 0 && <div className="create-step-guidance" id="create-step-guidance" role="status"><strong>完成本步还需要：</strong><ul>{currentIssues.map(issue => <li key={issue}>{issue}</li>)}</ul></div>}
        {step === 2 && scoreMethod === 'pointbuy' && pointsLeft > 0 && <p className="create-step-guidance">还有 {pointsLeft} 点未分配。可以继续保留，也可以使用上方推荐属性作为起点。</p>}
        {step === partyStep - 1 && incompleteSteps.some(([key]) => Number(key) !== step) && <aside className="create-step-guidance">前面的选择仍有缺项：{incompleteSteps.filter(([key]) => Number(key) !== step).map(([key, issues]) => <button type="button" className="btn-ghost" key={key} onClick={() => setStep(Number(key))}>返回{STEPS[Number(key) - 1]}：{issues.join('、')}</button>)}</aside>}
        <div className="scroll-ornament bottom">✦ ❧ ✦</div>
      </section>{/* end create-scroll */}

      {/* 底部全局导航条 */}
      <nav className="create-nav" aria-label="角色创建导航">
        <button
          type="button"
          className="btn-ghost create-nav-back"
          disabled={step === 1 || generatingParty || saving}
          onClick={() => setStep(s => Math.max(1, s - 1))}
        >◀ 上一步</button>
        <div className="step-counter">
          {step} / {STEPS.length}
          <span className="step-counter-label">
            {STEPS[step - 1] || ''}
          </span>
        </div>
        {step === styleStep && !isMultiplayerCreate ? (
          // 单人：最后一步是选择 DM 风格 → 开始冒险
          <button
            type="button"
            className="btn-gold create-nav-action create-nav-start"
            disabled={!dmStyle || !partyReady || generatingParty || saving}
            onClick={handleStartAdventure}
          >{saving ? '✦ 准备中… ✦' : '✦ 开始冒险 ✦'}</button>
        ) : step === partyStep - 1 ? (
          // 倒数第二步 = "装备选择"（或施法的"法术选择"等）
          // 单人：保存角色后选择独行或 AI 队伍
          // 多人：触发创建 + 认领到房间 + 返回房间页
          <button
            type="button"
            className="btn-gold create-nav-action create-nav-confirm"
            disabled={saving || appearanceBusy || !step1Valid || !step2Valid || !step3Valid || !step4Valid || !stepFeatValid}
            onClick={handleSaveAndContinue}
          >{saving
            ? (isMultiplayerCreate ? '✦ 加入房间中… ✦' : '✦ 保存角色中… ✦')
            : (isMultiplayerCreate ? '✦ 确认并返回房间 ✦' : '✦ 确认并选择队伍 ▶ ✦')
          }</button>
        ) : (
          <button
            type="button"
            className="btn-gold create-nav-action create-nav-next"
            aria-describedby={currentIssues.length ? 'create-step-guidance' : undefined}
            disabled={appearanceBusy || currentIssues.length > 0 || (step === partyStep && (!partyReady || generatingParty || saving))}
            onClick={() => setStep(s => Math.min(STEPS.length, s + 1))}
          >{STEPS[step] || '下一步'} ▶</button>
        )}
      </nav>
    </main>
  )
}
