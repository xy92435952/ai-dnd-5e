import { useState, useEffect, useCallback, useMemo, useSyncExternalStore } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { charactersApi, gameApi } from '../api/client'
import {
  BackIcon, ShieldIcon, HeartIcon, DiceD20Icon,
  BookIcon, ClassIcon, MagicIcon,
} from '../components/Icons'
import EntityMedallion from '../components/EntityMedallion'
import CharacterPortrait from '../components/CharacterPortrait'
import CharacterAppearanceSettings from '../components/CharacterAppearanceSettings'
import { genderLabel, portraitAsset } from '../utils/characterArt'
import { formatConditionWithDuration } from '../utils/conditionRules'
import { Divider } from '../components/Ornaments'
import InventoryPanel from '../components/inventory/InventoryPanel'
import CharacterCommandRecovery from '../components/inventory/CharacterCommandRecovery'
import MagicInitiateChoiceFields from '../components/feats/MagicInitiateChoiceFields'
import ArtificerInitiateChoiceFields from '../components/feats/ArtificerInitiateChoiceFields'
import { artificerInitiateChoiceError, isArtificerInitiate } from '../utils/artificerInitiate'
import SubclassChoiceFields from '../components/SubclassChoiceFields'
import GrantedSubclassSpells from '../components/GrantedSubclassSpells'
import MetamagicChoices from '../components/MetamagicChoices'
import RacialCantripLearningPanel from '../components/RacialCantripLearningPanel'
import MetamagicLearningPanel from '../components/MetamagicLearningPanel'
import { knownMetamagic, metamagicPlan } from '../utils/metamagic'
import { pactTomePlan } from '../utils/pactTome'
import PactTomeChoices from '../components/PactTomeChoices'
import EldritchInvocationPanel from '../components/EldritchInvocationPanel'
import PactTomeLearningPanel from '../components/PactTomeLearningPanel'
import MagicalSecretsChoices from '../components/MagicalSecretsChoices'
import MagicalSecretsLearningPanel from '../components/MagicalSecretsLearningPanel'
import { magicalSecretsPlan } from '../utils/magicalSecrets'
import { illusionCantripPlan } from '../utils/illusionCantrip'
import IllusionCantripChoice from '../components/IllusionCantripChoice'
import IllusionCantripLearningPanel from '../components/IllusionCantripLearningPanel'
import ThirdCasterSpellChoices from '../components/ThirdCasterSpellChoices'
import { unrestrictedSelection } from '../utils/thirdCaster'
import { spellReferencesForOptions } from '../utils/spellReferences'
import { availableSubclassChoices } from '../utils/subclassChoices'
import { ABILITY_ZH, BACKGROUND_INFO, CLASS_INFO, RACE_INFO } from '../data/dnd5e'
import { getClassEnKey, subclassSpellDetailsForLevel } from '../utils/characterCreate'
import {
  buildLevelUpAbilityChoicePlan,
  buildLevelUpFeatChoicePlan,
  buildLevelUpFightingStyleChoicePlan,
  buildLevelUpManeuverChoicePlan,
  buildLevelUpSpellChoicePlan,
  buildLevelUpSubclassChoicePlan,
} from '../utils/levelUpSpellChoices'
import {
  FEAT_ABILITY_OPTIONS,
  buildDefaultMagicInitiateChoice,
  featRequiresAbilityChoice,
  featRequiresMagicInitiateChoices,
  getMagicInitiateSelectionFailure,
  normalizeFeatAbility,
} from '../utils/characterCreate'
import '../styles/character-folio-v2.css'
import '../styles/session-chronicle.css'

// ── 常量 ──────────────────────────────────────────────────
const ABILITY_LABELS = {
  str: { en: 'STR', zh: '力量' },
  dex: { en: 'DEX', zh: '敏捷' },
  con: { en: 'CON', zh: '体质' },
  int: { en: 'INT', zh: '智力' },
  wis: { en: 'WIS', zh: '感知' },
  cha: { en: 'CHA', zh: '魅力' },
}

const SKILL_ABILITY_MAP = {
  '运动': 'str',
  '体操': 'dex', '巧手': 'dex', '隐匿': 'dex',
  '奥秘': 'int', '历史': 'int', '调查': 'int', '自然': 'int', '宗教': 'int',
  '驯兽': 'wis', '洞悉': 'wis', '医药': 'wis', '感知': 'wis', '求生': 'wis',
  '欺瞒': 'cha', '恐吓': 'cha', '表演': 'cha', '游说': 'cha',
  // English fallbacks
  'Athletics': 'str',
  'Acrobatics': 'dex', 'Sleight of Hand': 'dex', 'Stealth': 'dex',
  'Arcana': 'int', 'History': 'int', 'Investigation': 'int', 'Nature': 'int', 'Religion': 'int',
  'Animal Handling': 'wis', 'Insight': 'wis', 'Medicine': 'wis', 'Perception': 'wis', 'Survival': 'wis',
  'Deception': 'cha', 'Intimidation': 'cha', 'Performance': 'cha', 'Persuasion': 'cha',
}

const ALL_SKILLS = [
  '运动',
  '体操', '巧手', '隐匿',
  '奥秘', '历史', '调查', '自然', '宗教',
  '驯兽', '洞悉', '医药', '感知', '求生',
  '欺瞒', '恐吓', '表演', '游说',
]

const LANGUAGES_ZH = {
  Common: '通用语', Dwarvish: '矮人语', Elvish: '精灵语', Giant: '巨人语',
  Gnomish: '侏儒语', Goblin: '地精语', Halfling: '半身人语', Orc: '兽人语',
  Abyssal: '深渊语', Celestial: '天界语', Draconic: '龙语', 'Deep Speech': '深潜语',
  Infernal: '炼狱语', Primordial: '原初语', Sylvan: '木族语', Undercommon: '地底通用语',
  Druidic: '德鲁伊语', "Thieves' Cant": '盗贼黑话',
}
const FIGHTING_STYLES_ZH = {
  Archery: '箭术', Defense: '防御', Dueling: '决斗',
  'Great Weapon Fighting': '巨武器战斗', Protection: '守护', 'Two-Weapon Fighting': '双武器战斗',
}
const PREPARATION_ZH = { prepared: '准备施法', known: '已知法术', spellbook: '法术书', pact: '契约魔法' }
const CASTER_ZH = { full: '全施法者', half: '半施法者', third: '三分之一施法者', pact: '契约魔法', martial: '非施法者' }
const TOOLS_ZH = { 'Thieves Tools': '盗贼工具', "Thieves' Tools": '盗贼工具' }
const classLabel = value => CLASS_INFO[getClassEnKey(value)]?.zh || value
const subclassLabel = (value, characterClass) => CLASS_INFO[getClassEnKey(characterClass)]?.subclasses
  ?.find(subclass => subclass.name.toLowerCase() === value?.toLowerCase())?.zh || value

const LEVEL_UP_DESCRIPTION_KEYS = ['desc', 'description', 'summary', 'effect', 'details', 'text']
const subscribeCharacterCommand = callback => {
  window.addEventListener('character-command-change', callback)
  return () => window.removeEventListener('character-command-change', callback)
}

function levelUpOptionLabel(option, fallback = '') {
  if (typeof option === 'string') return option
  return option?.zh || option?.label || option?.name || option?.id || fallback
}

function levelUpOptionDescription(option) {
  if (!option || typeof option === 'string') return ''
  const detail = LEVEL_UP_DESCRIPTION_KEYS.map(key => option[key]).find(Boolean)
  if (Array.isArray(detail)) return detail.filter(Boolean).join(' ')
  return typeof detail === 'string' ? detail : ''
}

function levelUpChoiceValue(option) {
  if (typeof option === 'string') return option
  return option?.value || option?.id || option?.name || ''
}

export default function CharacterSheet() {
  const { characterId } = useParams()
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()

  const [char, setChar] = useState(null)
  const [partyMembers, setPartyMembers] = useState([])
  const [characterOptions, setCharacterOptions] = useState(null)
  const [levelUpSelections, setLevelUpSelections] = useState({
    magicalSecrets: {},
    unrestrictedSpells: [],
    spells: [],
    cantrips: [],
    replacementOld: '',
    replacementNew: '',
    abilityIncreases: {},
    featName: '',
    featAbility: '',
    magicInitiateClass: '',
    magicInitiateCantrips: [],
    magicInitiateSpell: '',
    subclassName: '',
    fightingStyleName: '',
    maneuvers: [],
  })
  const [levelUpBusy, setLevelUpBusy] = useState(false)
  const pendingCommand = useSyncExternalStore(subscribeCharacterCommand,
    () => charactersApi.pendingCommand?.(characterId) || null)
  const [levelUpNotice, setLevelUpNotice] = useState('')
  const [error, setError] = useState('')

  const loadCharacter = useCallback(async () => {
    try {
      const [data, optionsData] = await Promise.all([
        charactersApi.get(characterId),
        charactersApi.options ? charactersApi.options().catch(() => null) : Promise.resolve(null),
      ])
      setChar(data)
      if (optionsData) setCharacterOptions(optionsData)
      const sessionId = searchParams.get('sessionId')
      if (sessionId) {
        const session = await gameApi.getSession(sessionId)
        const party = [session.player, ...(session.companions || [])]
          .filter(member => member?.id && member.id !== characterId)
          .map(member => ({ id: member.id, name: member.name }))
        setPartyMembers(party)
      } else {
        setPartyMembers([])
      }
    } catch (e) {
      setError(e.message)
    }
  }, [characterId, searchParams])

  useEffect(() => { loadCharacter() }, [loadCharacter])

  const levelUpSpellPlan = useMemo(
    () => (char ? buildLevelUpSpellChoicePlan({ ...char, subclass: levelUpSelections.subclassName || char.subclass }, characterOptions || {}, { replacementOld: levelUpSelections.replacementOld }) : null),
    [char, characterOptions, levelUpSelections.subclassName, levelUpSelections.replacementOld],
  )
  const spellReferences = useMemo(() => spellReferencesForOptions(characterOptions || {}, char || {}), [characterOptions, char])
  const levelUpAbilityPlan = useMemo(
    () => (char ? buildLevelUpAbilityChoicePlan(char, characterOptions || {}) : null),
    [char, characterOptions],
  )
  const levelUpFeatPlan = useMemo(
    () => (char ? buildLevelUpFeatChoicePlan(char, characterOptions || {}) : null),
    [char, characterOptions],
  )
  const levelUpSubclassPlan = useMemo(
    () => (char ? buildLevelUpSubclassChoicePlan(char, characterOptions || {}) : null),
    [char, characterOptions],
  )
  const levelUpFightingStylePlan = useMemo(
    () => (char ? buildLevelUpFightingStyleChoicePlan(char, characterOptions || {}) : null),
    [char, characterOptions],
  )
  const levelUpManeuverPlan = useMemo(
    () => (char ? buildLevelUpManeuverChoicePlan(char, characterOptions || {}, levelUpSelections.subclassName) : null),
    [char, characterOptions, levelUpSelections.subclassName],
  )

  const levelUpSecretsPlan = useMemo(() => magicalSecretsPlan(
    char ? { ...char, subclass:levelUpSelections.subclassName || char.subclass } : null,
    characterOptions, levelUpSelections.magicalSecrets,
    { level:(char?.level || 0) + 1, exclude:[...(levelUpSelections.spells || []),
      ...(levelUpSelections.cantrips || []), levelUpSelections.replacementNew].filter(Boolean) }),
  [char, characterOptions, levelUpSelections])

  const levelUpIllusionPlan = useMemo(() => illusionCantripPlan(char?.level === 1 ? {
    ...char, level: 2, subclass: levelUpSelections.subclassName || char.subclass,
  } : null, characterOptions, levelUpSelections.illusionCantrip, { cantrips: levelUpSelections.cantrips }),
  [char, characterOptions, levelUpSelections.subclassName, levelUpSelections.illusionCantrip, levelUpSelections.cantrips])

  const resetLevelUpSelections = useCallback(() => {
    setLevelUpSelections({
      magicalSecrets: {},
      unrestrictedSpells: [],
      spells: [],
      cantrips: [],
      replacementOld: '',
      replacementNew: '',
      abilityIncreases: {},
      featName: '',
      featAbility: '',
      magicInitiateClass: '',
      magicInitiateCantrips: [],
      magicInitiateSpell: '',
      subclassName: '',
      fightingStyleName: '',
      maneuvers: [],
    })
  }, [])

  const toggleLevelUpChoice = useCallback((kind, value, capacity) => {
    const key = kind === 'cantrip' ? 'cantrips' : 'spells'
    setLevelUpSelections(prev => {
      const current = prev[key] || []
      if (current.includes(value)) {
        return { ...prev, [key]: current.filter(item => item !== value) }
      }
      if (current.length >= capacity) return prev
      const next = { ...prev, [key]: [...current, value] }
      if (kind === 'spell' && next.replacementNew === value) next.replacementNew = ''
      return next
    })
  }, [])

  const toggleLevelUpManeuver = useCallback((value, capacity) => {
    setLevelUpSelections(prev => {
      const current = prev.maneuvers || []
      if (current.includes(value)) {
        return { ...prev, maneuvers: current.filter(item => item !== value) }
      }
      if (current.length >= capacity) return prev
      return { ...prev, maneuvers: [...current, value] }
    })
  }, [])

  const adjustLevelUpAbility = useCallback((ability, change) => {
    setLevelUpSelections(prev => {
      const current = prev.abilityIncreases || {}
      const currentValue = Number(current[ability] || 0)
      const maxIncrease = levelUpAbilityPlan?.abilityOptions?.[ability]?.maxIncrease || 0
      const total = Object.values(current).reduce((sum, value) => sum + (Number(value) || 0), 0)
      const nextValue = Math.max(0, Math.min(maxIncrease, currentValue + change))
      const nextTotal = total - currentValue + nextValue

      if (nextTotal > (levelUpAbilityPlan?.abilityCapacity || 0)) return prev

      const nextIncreases = { ...current }
      if (nextValue > 0) nextIncreases[ability] = nextValue
      else delete nextIncreases[ability]
      return {
        ...prev,
        abilityIncreases: nextIncreases,
        featName: '',
        featAbility: '',
        magicInitiateClass: '',
        magicInitiateCantrips: [],
        magicInitiateSpell: '',
      }
    })
  }, [levelUpAbilityPlan])

  const handleLevelUp = useCallback(async () => {
    if (!char || levelUpBusy || pendingCommand || levelUpSpellPlan?.identityError
        || !levelUpSecretsPlan.valid || !levelUpIllusionPlan.valid) return
    setLevelUpBusy(true)
    setError('')
    setLevelUpNotice('')

    const payload = { use_average_hp: true }
    const abilityIncreases = Object.fromEntries(
      Object.entries(levelUpSelections.abilityIncreases || {})
        .filter(([, value]) => Number(value) > 0),
    )
    if (levelUpSelections.featName) {
      payload.feat_choice = { name: levelUpSelections.featName }
      if (featRequiresAbilityChoice(payload.feat_choice)) {
        payload.feat_choice.ability = normalizeFeatAbility(levelUpSelections.featAbility)
      }
      if (featRequiresMagicInitiateChoices(payload.feat_choice)) {
        payload.feat_choice.spellcasting_class = levelUpSelections.magicInitiateClass
        payload.feat_choice.cantrips = levelUpSelections.magicInitiateCantrips
        payload.feat_choice.spell = levelUpSelections.magicInitiateSpell
      }
      if (isArtificerInitiate(payload.feat_choice)) {
        Object.assign(payload.feat_choice, levelUpSelections.artificerInitiate)
      }
    }
    else if (Object.keys(abilityIncreases).length) payload.ability_score_increases = abilityIncreases
    if (levelUpSelections.subclassName) payload.subclass_choice = levelUpSelections.subclassName
    if (Object.keys(levelUpSelections.featureChoices || {}).length) payload.feature_choices = levelUpSelections.featureChoices
    if (levelUpSelections.tomeCantrips != null) payload.tome_cantrips = levelUpSelections.tomeCantrips
    if (levelUpSecretsPlan.hasSelection) payload.magical_secrets = levelUpSecretsPlan.selected
    if (levelUpIllusionPlan.selected) payload.illusion_cantrip = levelUpIllusionPlan.selected
    if (metamagicPlan(char.char_class, char.level + 1).capacity) payload.metamagic_choices =
      metamagicPlan(char.char_class, char.level + 1, levelUpSelections.metamagic, knownMetamagic(char)).selected
    if (levelUpSelections.fightingStyleName) payload.fighting_style_choice = levelUpSelections.fightingStyleName
    if (levelUpSelections.maneuvers.length) payload.maneuver_choices = levelUpSelections.maneuvers
    if (levelUpManeuverPlan?.canReplace && levelUpSelections.maneuverReplacementOld && levelUpSelections.maneuverReplacementNew) {
      payload.maneuver_replacement = { old_maneuver: levelUpSelections.maneuverReplacementOld,
        new_maneuver: levelUpSelections.maneuverReplacementNew }
    }
    if (levelUpSelections.spells.length) payload.learned_spells = levelUpSelections.spells
    if (levelUpSpellPlan?.thirdCaster) {
      payload.unrestricted_spells = unrestrictedSelection(levelUpSpellPlan.thirdCaster, levelUpSelections.spells,
        levelUpSpellPlan.thirdCasterDetails, levelUpSelections.unrestrictedSpells).names
    }
    if (levelUpSelections.cantrips.length) payload.learned_cantrips = levelUpSelections.cantrips
    const selectedLearnedSpells = new Set(levelUpSelections.spells || [])
    const hasReplacementOverlap = selectedLearnedSpells.has(levelUpSelections.replacementOld)
      || selectedLearnedSpells.has(levelUpSelections.replacementNew)
    if (levelUpSelections.replacementOld && levelUpSelections.replacementNew && !hasReplacementOverlap) {
      payload.spell_replacements = [{
        old_spell: levelUpSelections.replacementOld,
        new_spell: levelUpSelections.replacementNew,
      }]
    }

    try {
      payload.expected_level = char.level
      const result = await charactersApi.levelUp(char.id, payload)
      if (result?.character_snapshot || result?.character) setChar(result.character_snapshot || result.character)
      resetLevelUpSelections()
      setLevelUpNotice('升级完成')
    } catch (e) {
      setError(e.message)
    } finally {
      setLevelUpBusy(false)
    }
  }, [char, levelUpBusy, pendingCommand, levelUpSelections, levelUpSpellPlan, levelUpSecretsPlan, levelUpIllusionPlan, levelUpManeuverPlan?.canReplace, resetLevelUpSelections])

  if (error && !char) {
    return (
      <main className="character-sheet-state-shell" aria-label="角色卡加载失败">
        <div className="character-sheet-state-panel">
          <p className="character-sheet-state-error" role="alert">{error}</p>
          <button type="button" className="btn-fantasy character-sheet-state-back" onClick={() => navigate(-1)}>
            <BackIcon size={14} className="character-sheet-inline-icon" /> 返回
          </button>
        </div>
      </main>
    )
  }

  if (!char) {
    return (
      <main className="character-sheet-state-shell" aria-label="角色卡加载中">
        <p className="character-sheet-loading-text" role="status">加载角色数据...</p>
      </main>
    )
  }

  const derived = char.derived || {}
  const mods = derived.ability_modifiers || {}
  const saves = derived.saving_throws || {}
  const scores = char.ability_scores || {}
  const hpMax = char.hp_max || derived.hp_max || char.hp_current || 1
  const hpCur = char.hp_current || 0
  const hpPct = Math.max(0, Math.min(100, Math.round((hpCur / hpMax) * 100)))
  const hpTone = hpPct > 60 ? 'healthy' : hpPct > 30 ? 'wounded' : 'critical'
  const profBonus = derived.proficiency_bonus || 2
  const passivePerception = 10 + (mods.wis || 0) + ((char.proficient_skills || []).includes('感知') || (char.proficient_skills || []).includes('Perception') ? profBonus : 0)
  const slotsMax = derived.spell_slots_max || {}
  const slotsCur = char.spell_slots || {}
  const rangerGrants = getClassEnKey(char.char_class) === 'Ranger'
    ? subclassSpellDetailsForLevel(characterOptions, char.subclass, char.level).filter(spell => spell.bonus_known) : []
  const bonusKnown = rangerGrants.length ? rangerGrants : (char.bonus_known_spells || []).map(name => ({ name }))
  const bonusNames = new Set(bonusKnown.map(spell => spellReferences.canonical(spell.name)))
  const knownSpells = (char.known_spells || []).filter(name => !bonusNames.has(spellReferences.canonical(name)))
  const preparedSpells = (char.prepared_spells || []).filter(name => !bonusNames.has(spellReferences.canonical(name)))

  const fmtMod = (v) => v >= 0 ? `+${v}` : `${v}`
  const coreStats = [
    {
      key: 'hp',
      label: '生命值',
      value: `${hpCur} / ${hpMax}`,
      tone: 'hp',
      hpTone,
      icon: <HeartIcon size={12} className="character-sheet-stat-icon character-sheet-hp-icon" />,
      meter: {
        value: hpCur,
        max: hpMax,
        percent: hpPct,
        tone: hpTone,
      },
    },
    {
      key: 'ac',
      label: '护甲等级',
      value: derived.ac || 10,
      tone: 'ac',
      icon: <ShieldIcon size={12} color="var(--blue-light)" className="character-sheet-stat-icon" />,
    },
    {
      key: 'initiative',
      label: '先攻',
      value: fmtMod(derived.initiative || 0),
      tone: 'initiative',
      icon: <DiceD20Icon size={12} color="var(--gold)" className="character-sheet-stat-icon" />,
    },
    {
      key: 'prof-passive',
      label: '熟练 / 被动感知',
      value: (
        <>
          +{profBonus} <span className="character-sheet-stat-separator">/</span> {passivePerception}
        </>
      ),
      tone: 'passive',
      compact: true,
    },
  ]

  return (
    <main className="character-sheet-page" aria-label={`角色卡：${char.name}`}>
      {/* Header */}
      <header className="character-sheet-header" aria-label="角色卡顶部栏">
        <button type="button" className="btn-ghost character-sheet-back" onClick={() => navigate(-1)}>
          ⬅ 返回
        </button>
        <div className="display-title character-sheet-header-title">☙ 角色卡 ❧</div>
        <div className="character-sheet-header-spacer" />
      </header>

      {/* Main content */}
      <div className="character-sheet-content character-folio-v2-content">
        {error && (
          <p className="character-sheet-inline-error" role="alert">{error}</p>
        )}

        <div className="character-folio-layout">
          <aside className="character-folio-left-col">
            {/* ── Identity Section ── */}
            <section className="panel-ornate character-sheet-identity-card" aria-label="角色身份">
          <div className="character-sheet-identity-row">
            {portraitAsset(char) ? <CharacterPortrait entity={char} className="appearance-sheet-portrait" /> : <EntityMedallion entity={char} size="xl" />}
            <div className="character-sheet-identity-body">
              <div className="display-title character-sheet-name">{char.name}</div>
              <div className="eyebrow character-sheet-identity-meta">
                {RACE_INFO[char.race]?.zh || char.race} · {classLabel(char.char_class)} · {char.level} 级
                {' · '}{genderLabel(char)}
                {char.subclass && ` · ${subclassLabel(char.subclass, char.char_class)}`}
              </div>
              {char.background && (
                <p className="character-sheet-background">
                  {BACKGROUND_INFO[char.background]?.zh || char.background}
                  {char.alignment && ` · ${char.alignment}`}
                </p>
              )}
            </div>
          </div>
          <CharacterAppearanceSettings key={char.id} character={char} onSaved={updated => setChar(previous => ({ ...previous, ...updated }))} />
        </section>

        {char.chronicle_legacy?.length > 0 && (
          <section className="panel-ornate character-legacy-panel" aria-label="传奇头衔与伤疤传承">
            <h2 className="character-sheet-section-title">传奇头衔与伤疤传承</h2>
            <ul className="character-legacy-list">
              {[...char.chronicle_legacy].reverse().map(entry => <li key={entry.id}>
                <strong>{entry.title}</strong>
                <p>{entry.scar}</p>
                <small>来自「{entry.module_name}」</small>
              </li>)}
            </ul>
          </section>
        )}

        {/* ── Core Stats Row ── */}
        <section className="character-sheet-core-grid" aria-label="核心数值" role="list">
          {coreStats.map(stat => (
            <article
              key={stat.key}
              className={`panel character-sheet-stat-card character-sheet-stat-card-${stat.tone}`}
              role="listitem"
              aria-label={`${stat.label} ${typeof stat.value === 'string' || typeof stat.value === 'number' ? stat.value : ''}`.trim()}
              data-hp-tone={stat.hpTone || undefined}
            >
              <p className="character-sheet-stat-label">
                {stat.icon}
                {stat.label}
              </p>
              {stat.meter && (
                <div
                  className="character-sheet-hp-meter"
                  role="meter"
                  aria-label="生命值比例"
                  aria-valuemin="0"
                  aria-valuemax={stat.meter.max}
                  aria-valuenow={stat.meter.value}
                  data-hp-tone={stat.meter.tone}
                >
                  <div
                    className="character-sheet-hp-meter-fill"
                    style={{
                      '--character-sheet-hp-width': `${stat.meter.percent}%`,
                    }}
                  />
                </div>
              )}
              <p
                className={`character-sheet-stat-value${stat.compact ? ' character-sheet-stat-value-compact' : ''}`}
              >
                {stat.value}
              </p>
            </article>
          ))}
        </section>

        {/* ── Ability Scores ── */}
        <section className="panel character-sheet-ability-panel" aria-label="能力值">
          <SectionTitle>能力值</SectionTitle>
          <div className="character-sheet-ability-grid" role="list" aria-label="能力值列表">
            {Object.entries(ABILITY_LABELS).map(([key, label]) => {
              const score = scores[key] || 10
              const mod = mods[key] || 0
              return (
                <article
                  key={key}
                  className="ability-card character-sheet-ability-card"
                  role="listitem"
                  aria-label={`${label.zh} ${score} ${fmtMod(mod)}`}
                >
                  <p className="label character-sheet-ability-label">
                    {label.zh}
                  </p>
                  <p className="score character-sheet-ability-score">{score}</p>
                  <p className={`mod character-sheet-ability-mod${mod < 0 ? ' neg' : ''}`}>
                    {fmtMod(mod)}
                  </p>
                </article>
              )
            })}
          </div>
        </section>
          </aside>

          <div className="character-folio-right-col">
        <div className="character-sheet-two-column-grid">
          {/* ── Saving Throws ── */}
          <section className="panel character-sheet-check-panel" aria-label="豁免检定">
            <SectionTitle>豁免检定</SectionTitle>
            <div className="character-sheet-check-list" role="list" aria-label="豁免检定列表">
              {Object.entries(ABILITY_LABELS).map(([key, label]) => {
                const prof = (char.proficient_saves || []).includes(key)
                const val = saves[key] || (mods[key] || 0)
                return (
                  <div
                    key={key}
                    className="character-sheet-check-row"
                    data-proficient={prof ? 'true' : 'false'}
                    role="listitem"
                    aria-label={`${label.zh} ${fmtMod(val)}${prof ? ' 熟练' : ''}`}
                  >
                    <span className="character-sheet-proficiency-dot" aria-hidden="true" />
                    <span className="character-sheet-check-label">{label.zh}</span>
                    <span className="character-sheet-check-value">
                      {fmtMod(val)}
                    </span>
                  </div>
                )
              })}
            </div>
          </section>

          {/* ── Skills ── */}
          <section className="panel character-sheet-check-panel" aria-label="技能">
            <SectionTitle>技能</SectionTitle>
            <div className="character-sheet-skill-list" role="list" aria-label="技能列表">
              {ALL_SKILLS.map(skill => {
                const prof = (char.proficient_skills || []).includes(skill)
                const abilKey = SKILL_ABILITY_MAP[skill] || 'str'
                const mod = mods[abilKey] || 0
                const val = prof ? mod + profBonus : mod
                return (
                  <div
                    key={skill}
                    className="character-sheet-skill-row"
                    data-proficient={prof ? 'true' : 'false'}
                    role="listitem"
                    aria-label={`${skill} ${ABILITY_LABELS[abilKey]?.en || abilKey} ${fmtMod(val)}${prof ? ' 熟练' : ''}`}
                  >
                    <span className="character-sheet-proficiency-dot character-sheet-proficiency-dot-sm" aria-hidden="true" />
                    <span className="character-sheet-skill-label">
                      {skill}
                      <span className="character-sheet-skill-ability">({ABILITY_LABELS[abilKey]?.en})</span>
                    </span>
                    <span className="character-sheet-check-value">
                      {fmtMod(val)}
                    </span>
                  </div>
                )
              })}
            </div>
          </section>
        </div>

        <InventoryPanel
          character={char}
          showRecovery={false}
          partyMembers={partyMembers}
          onCharacterChange={setChar}
          onError={setError}
        />

        <CharacterCommandRecovery characterId={char.id} onError={setError} onRecovered={result => {
          if (result.character_snapshot) setChar(result.character_snapshot)
          if (result.level_up_details) {
            resetLevelUpSelections()
            setLevelUpNotice('升级结果已确认')
          }
          setError(null)
        }} />
        <IllusionCantripLearningPanel key={`illusion-${char.id}`} character={char} options={characterOptions}
          blocked={Boolean(pendingCommand)} onChanged={setChar} onError={setError} />
        <RacialCantripLearningPanel key={`racial-${char.id}`} character={char} options={characterOptions}
          blocked={Boolean(pendingCommand)} onChanged={setChar} onError={setError} />
        <EldritchInvocationPanel key={`invocations-${char.id}`} character={char}
          blocked={Boolean(pendingCommand)} onChanged={setChar} onError={setError} />
        <PactTomeLearningPanel key={`tome-${char.id}`} character={char} options={characterOptions}
          blocked={Boolean(pendingCommand)} onChanged={setChar} onError={setError} />
        <MagicalSecretsLearningPanel key={`secrets-${char.id}`} character={char} options={characterOptions}
          blocked={Boolean(pendingCommand)} onChanged={setChar} onError={setError} />
        <MetamagicLearningPanel key={char.id} character={char} options={characterOptions?.metamagic_options}
          blocked={Boolean(pendingCommand)} onChanged={setChar} onError={setError} />
        <LevelUpPanel
          secretsPlan={levelUpSecretsPlan}
          illusionPlan={levelUpIllusionPlan}
          tomePlan={char.class_resources?.pact_boon ? null : pactTomePlan(char.char_class, char.level + 1,
            levelUpSelections.tomeCantrips, characterOptions, char.spell_source_policy)}
          maxLevel={char.level >= 20}
          metamagicOptions={characterOptions?.metamagic_options}
          metamagic={metamagicPlan(char.char_class, char.level + 1, levelUpSelections.metamagic, knownMetamagic(char))}
          blocked={Boolean(pendingCommand)}
          featureChoices={availableSubclassChoices(characterOptions?.subclass_feature_choices, getClassEnKey(char.char_class),
            levelUpSelections.subclassName || char.subclass, char.level + 1, char.class_resources?.feature_choices, char.fighting_style)}
          advancement={char.advancement}
          onImportProgression={async () => {
            try {
              await gameApi.importProgression(char.advancement.session_id || searchParams.get('sessionId'))
              await loadCharacter()
            } catch (error) { setError(error.message) }
          }}
          spellPlan={levelUpSpellPlan}
          abilityPlan={levelUpAbilityPlan}
          featPlan={levelUpFeatPlan}
          subclassPlan={levelUpSubclassPlan}
          fightingStylePlan={levelUpFightingStylePlan}
          maneuverPlan={levelUpManeuverPlan}
          selections={levelUpSelections}
          onToggleChoice={toggleLevelUpChoice}
          onToggleManeuver={toggleLevelUpManeuver}
          onAdjustAbility={adjustLevelUpAbility}
          onSelectionChange={setLevelUpSelections}
          onLevelUp={handleLevelUp}
          busy={levelUpBusy}
          notice={levelUpNotice}
        />

        {/* ── Spell Slots ── */}
        {Object.keys(slotsMax).length > 0 && (
          <section className="panel character-sheet-spell-slot-panel" aria-label="法术位">
            <SectionTitle>
              <MagicIcon size={14} className="character-sheet-section-icon" />
              法术位
            </SectionTitle>
            <div className="character-sheet-spell-slot-grid" role="list" aria-label="法术位列表">
              {Object.entries(slotsMax).map(([lvl, max]) => {
                const cur = slotsCur[lvl] ?? max
                return (
                  <article
                    key={lvl}
                    className="character-sheet-spell-slot-card"
                    role="listitem"
                    aria-label={`${lvl[0]}环法术位 ${cur}/${max}`}
                  >
                    <p className="character-sheet-spell-slot-level">
                      {lvl[0]}环
                    </p>
                    <div className="character-sheet-spell-slot-pips" aria-hidden="true">
                      {Array.from({ length: max }).map((_, i) => (
                        <span
                          key={i}
                          className={`character-sheet-spell-slot-pip${i < cur ? ' filled' : ''}`}
                        />
                      ))}
                    </div>
                    <p className="character-sheet-spell-slot-count">{cur}/{max}</p>
                  </article>
                )
              })}
            </div>
          </section>
        )}

        {/* ── Known / Prepared Spells ── */}
        {((char.cantrips || []).length > 0 || knownSpells.length > 0 || preparedSpells.length > 0 || bonusKnown.length > 0) && (
          <section className="panel character-sheet-spell-list-panel" aria-label="法术列表">
            <SectionTitle>
              <BookIcon size={14} className="character-sheet-section-icon" />
              法术列表
            </SectionTitle>

            {(char.cantrips || []).length > 0 && (
              <div className="character-sheet-spell-group">
                <p className="character-sheet-spell-group-title character-sheet-spell-group-title-cantrip">
                  戏法 (无限使用)
                </p>
                <div className="character-sheet-spell-tag-list" role="list" aria-label="戏法列表">
                  {char.cantrips.map(s => (
                    <span
                      key={s}
                      className="character-sheet-spell-tag character-sheet-spell-tag-cantrip"
                      role="listitem"
                      aria-label={spellReferences.canonical(s)}
                    >
                      {spellReferences.canonical(s)}
                    </span>
                  ))}
                </div>
              </div>
            )}

            <GrantedSubclassSpells spells={bonusKnown} label="子职业额外已知法术" />
            {preparedSpells.length > 0 && (
              <div className="character-sheet-spell-group">
                <p className="character-sheet-spell-group-title character-sheet-spell-group-title-prepared">
                  已准备法术
                </p>
                <div className="character-sheet-spell-tag-list" role="list" aria-label="已准备法术列表">
                  {preparedSpells.map(s => (
                    <span
                      key={s}
                      className="character-sheet-spell-tag character-sheet-spell-tag-prepared"
                      role="listitem"
                      aria-label={spellReferences.canonical(s)}
                    >
                      {spellReferences.canonical(s)}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {knownSpells.length > 0 && (
              <div className="character-sheet-spell-group">
                <p className="character-sheet-spell-group-title character-sheet-spell-group-title-known">
                  已知法术
                </p>
                <div className="character-sheet-spell-tag-list" role="list" aria-label="已知法术列表">
                  {knownSpells.map(s => (
                    <span
                      key={s}
                      className="character-sheet-spell-tag character-sheet-spell-tag-known"
                      role="listitem"
                      aria-label={spellReferences.canonical(s)}
                    >
                      {spellReferences.canonical(s)}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </section>
        )}

        {/* ── Class Features ── */}
        <section className="panel character-sheet-feature-panel" aria-label="职业特性">
          <SectionTitle>职业特性</SectionTitle>
          <div className="character-sheet-feature-list" role="list" aria-label="职业特性列表">
            {char.fighting_style && (
              <FeatureTag
                label="战斗风格"
                value={FIGHTING_STYLES_ZH[char.fighting_style] || char.fighting_style}
                tone="red"
              />
            )}
            {(char.feats || []).map((f, i) => (
              <FeatureTag
                key={i}
                label="专长"
                value={f.zh || characterOptions?.feats?.[typeof f === 'string' ? f : f.name]?.zh
                  || (typeof f === 'string' ? f : f.name)}
                tone="gold"
              />
            ))}
            {char.subclass && (
              <FeatureTag
                label="子职业"
                value={subclassLabel(char.subclass, char.char_class)}
                tone="arcane"
              />
            )}
            {derived.caster_type && (
              <FeatureTag
                label="施法类型"
                value={CASTER_ZH[derived.caster_type] || PREPARATION_ZH[derived.caster_type] || derived.caster_type}
                tone="blue"
              />
            )}
            {!char.fighting_style && !(char.feats || []).length && !char.subclass && !derived.caster_type && (
              <p className="character-sheet-empty-note">暂无特殊职业特性</p>
            )}
          </div>
        </section>

        {/* ── Languages & Tools ── */}
        <div className="character-sheet-two-column-grid">
          <section className="panel character-sheet-proficiency-panel" aria-label="语言">
            <SectionTitle>语言</SectionTitle>
            {(char.languages || []).length > 0 ? (
              <div className="character-sheet-proficiency-tag-list" role="list" aria-label="语言列表">
                {char.languages.map(l => (
                  <span
                    key={l}
                    className="tag tag-info character-sheet-proficiency-tag"
                    role="listitem"
                    aria-label={LANGUAGES_ZH[l] || l}
                  >
                    {LANGUAGES_ZH[l] || l}
                  </span>
                ))}
              </div>
            ) : (
              <p className="character-sheet-empty-note">通用语</p>
            )}
          </section>
          <section className="panel character-sheet-proficiency-panel" aria-label="工具熟练">
            <SectionTitle>工具熟练</SectionTitle>
            {(char.tool_proficiencies || []).length > 0 ? (
              <div className="character-sheet-proficiency-tag-list" role="list" aria-label="工具熟练列表">
                {char.tool_proficiencies.map(t => (
                  <span
                    key={t}
                    className="tag tag-info character-sheet-proficiency-tag"
                    role="listitem"
                    aria-label={TOOLS_ZH[t] || t}
                  >
                    {TOOLS_ZH[t] || t}
                  </span>
                ))}
              </div>
            ) : (
              <p className="character-sheet-empty-note">无</p>
            )}
          </section>
        </div>

        {/* ── Conditions ── */}
        {(char.conditions || []).length > 0 && (
          <section className="panel character-sheet-condition-panel" aria-label="状态条件">
            <SectionTitle>
              <span className="character-sheet-condition-title">状态条件</span>
            </SectionTitle>
            <div className="character-sheet-condition-list" role="list" aria-label="状态条件列表">
              {char.conditions.map(c => {
                const label = formatConditionWithDuration(c, char.condition_durations || {})
                return (
                  <span
                    key={c}
                    className="character-sheet-condition-tag"
                    role="listitem"
                    aria-label={label}
                  >
                    {label}
                  </span>
                )
              })}
            </div>
          </section>
        )}
          </div>
        </div>

        {/* Bottom spacer */}
        <div className="character-sheet-bottom-spacer" aria-hidden="true" />
      </div>
    </main>
  )
}

// ── Sub-components ────────────────────────────────────────

function LevelUpPanel({
  secretsPlan,
  illusionPlan,
  tomePlan,
  maxLevel = false,
  metamagic,
  metamagicOptions,
  featureChoices = [],
  advancement,
  onImportProgression,
  spellPlan,
  abilityPlan,
  featPlan,
  subclassPlan,
  fightingStylePlan,
  maneuverPlan,
  selections,
  onToggleChoice,
  onToggleManeuver,
  onAdjustAbility,
  onSelectionChange,
  onLevelUp,
  busy,
  blocked,
  notice,
}) {
  const plan = spellPlan || abilityPlan || featPlan || subclassPlan || fightingStylePlan || maneuverPlan
  if (!plan) return null
  if (maxLevel) return <section className="panel metamagic-learning-panel" aria-label="最高等级"><p>已达到20级。</p></section>

  const hasSpellChoices = (spellPlan?.spellOptions || []).length > 0 && spellPlan.spellCapacity > 0
  const hasCantripChoices = (spellPlan?.cantripOptions || []).length > 0 && spellPlan.cantripCapacity > 0
  const selectedLearnedSpells = new Set(selections.spells || [])
  const replacementNewOptions = (spellPlan?.replacementNewOptions || [])
    .filter(spell => !selectedLearnedSpells.has(spell))
  const hasReplacementChoices = spellPlan?.canReplaceSpell && (replacementNewOptions.length > 0 || Boolean(selections.replacementOld))
  const hasAbilityChoices = abilityPlan?.isAsiLevel && abilityPlan.abilityCapacity > 0
  const hasFeatChoices = featPlan?.isFeatChoiceLevel && (featPlan?.featOptions || []).length > 0
  const hasSubclassChoices = subclassPlan?.isSubclassChoiceLevel && (subclassPlan?.subclassOptions || []).length > 0
  const hasFightingStyleChoices = fightingStylePlan?.isFightingStyleChoiceLevel && (fightingStylePlan?.styleOptions || []).length > 0
  const hasManeuverChoices = maneuverPlan?.isBattleMaster && maneuverPlan.requiredChoices > 0 && (maneuverPlan?.maneuverOptions || []).length > 0
  const selectedSpellCount = selections.spells.length
  const selectedCantripCount = selections.cantrips.length
  const selectedManeuverCount = selections.maneuvers.length
  const selectedAbilityTotal = Object.values(selections.abilityIncreases || {})
    .reduce((sum, value) => sum + (Number(value) || 0), 0)
  const selectedFeat = (featPlan?.featOptions || []).find(feat => feat.name === selections.featName)
  const selectedFeatRequiresAbility = featRequiresAbilityChoice(selectedFeat || { name: selections.featName })
  const selectedFeatRequiresArtificerInitiate = isArtificerInitiate(selections.featName)
  const artificerInitiateFailure = selectedFeatRequiresArtificerInitiate
    ? artificerInitiateChoiceError(selections.artificerInitiate, featPlan?.artificerInitiateOptions)
    : ''
  const selectedFeatRequiresMagicInitiate = featRequiresMagicInitiateChoices(selectedFeat || { name: selections.featName })
  const selectedFeatMagicInitiateFailure = selectedFeatRequiresMagicInitiate
    ? getMagicInitiateSelectionFailure({
      name: selections.featName,
      spellcasting_class: selections.magicInitiateClass,
      cantrips: selections.magicInitiateCantrips,
      spell: selections.magicInitiateSpell,
    }, featPlan?.magicInitiateSpellOptions || {})
    : ''
  const hasProgressionChoices = hasSpellChoices || hasCantripChoices || hasReplacementChoices
    || hasAbilityChoices || hasFeatChoices || hasSubclassChoices || hasFightingStyleChoices || hasManeuverChoices
  const hasCompletedAsiChoice = !hasAbilityChoices
    || Boolean(
      selections.featName
      && selectedFeat
      && !selectedFeat.unavailableReason
      && (!selectedFeatRequiresAbility || normalizeFeatAbility(selections.featAbility))
      && !selectedFeatMagicInitiateFailure
      && !artificerInitiateFailure
    )
    || selectedAbilityTotal === abilityPlan.abilityCapacity
  const hasCompletedSubclassChoice = !hasSubclassChoices || Boolean(selections.subclassName)
  const hasCompletedFightingStyleChoice = !hasFightingStyleChoices || Boolean(selections.fightingStyleName)
  const hasCompletedManeuverChoice = !hasManeuverChoices || selectedManeuverCount === maneuverPlan.requiredChoices
  const maneuverReplacementOptions = (maneuverPlan?.maneuverOptions || []).filter(option => !selections.maneuvers.includes(option.id))
  const hasCompletedManeuverReplacement = !maneuverPlan?.canReplace || !selections.maneuverReplacementOld
    || maneuverReplacementOptions.some(option => option.id === selections.maneuverReplacementNew)
  const thirdSelection = unrestrictedSelection(spellPlan?.thirdCaster, selections.spells,
    spellPlan?.thirdCasterDetails, selections.unrestrictedSpells)
  const hasCompletedThirdCaster = !spellPlan?.thirdCaster || (
    selectedSpellCount === spellPlan.spellCapacity && selectedCantripCount === spellPlan.cantripCapacity
    && !thirdSelection.error
    && (!spellPlan.thirdCaster.required_cantrip || selections.cantrips.includes(spellPlan.thirdCaster.required_cantrip))
    && (!selections.replacementNew || replacementNewOptions.includes(selections.replacementNew)))
  const canSubmitLevelUp = hasCompletedAsiChoice
    && (!secretsPlan || secretsPlan.valid)
    && (!illusionPlan || illusionPlan.valid)
    && (!tomePlan || tomePlan.valid)
    && (!metamagic || metamagic.valid)
    && !spellPlan?.identityError
    && (!selections.replacementOld || replacementNewOptions.includes(selections.replacementNew))
    && advancement?.available !== false
    && hasCompletedSubclassChoice
    && hasCompletedFightingStyleChoice
    && hasCompletedManeuverChoice
    && hasCompletedManeuverReplacement
    && hasCompletedThirdCaster
  const selectedSubclass = (subclassPlan?.subclassOptions || [])
    .find(option => levelUpChoiceValue(option) === selections.subclassName)
  const selectedFightingStyle = (fightingStylePlan?.styleOptions || [])
    .find(option => levelUpChoiceValue(option) === selections.fightingStyleName)

  return (
    <section
      className="panel character-sheet-level-up-panel"
      aria-label={`角色升级 ${plan.currentLevel} 级至 ${plan.nextLevel} 级`}
    >
      <SectionTitle>角色升级</SectionTitle>
      {spellPlan?.identityError && <p role="alert">{spellPlan.identityError}</p>}
      {advancement?.mode === 'milestone' && <p role="status">
        {advancement.available ? `已获得成长里程碑，可成长至 ${advancement.level_cap} 级。`
          : advancement.configured ? '完成下一阶段成长里程碑后开放升级。' : '本战役尚未配置成长里程碑，当前等级保持不变。'}
      </p>}
      {advancement?.mode === 'character_creation' && <p>角色创建阶段：可调整起始等级，加入战役后按成长里程碑升级。</p>}
      {advancement?.can_import && <button className="btn-fantasy" onClick={onImportProgression}>载入模组中的成长里程碑</button>}

      <div className={`character-sheet-level-up-header${hasProgressionChoices ? ' has-progress' : ''}`}>
        <div className="character-sheet-level-up-summary">
          <p
            className="character-sheet-level-up-level"
            aria-label={`${plan.currentLevel} 级至 ${plan.nextLevel} 级`}
          >
            {plan.currentLevel} 级 → {plan.nextLevel} 级
          </p>
          <p className="character-sheet-level-up-class">
            {classLabel(plan.classKey) || '职业'}
            {spellPlan?.preparationType && ` · ${PREPARATION_ZH[spellPlan.preparationType] || spellPlan.preparationType}`}
          </p>
        </div>
        <button
          type="button"
          className="btn-fantasy character-sheet-level-up-submit"
          onClick={onLevelUp}
          disabled={busy || blocked || !canSubmitLevelUp}
        >
          {busy ? '正在升级…' : '升级'}
        </button>
      </div>

      {hasSubclassChoices && (
        <div className="character-sheet-level-up-field">
          <label className="character-sheet-level-up-label">
            子职业
            <select
              className="character-sheet-level-up-select"
              aria-label="选择子职业"
              value={selections.subclassName}
              onChange={(event) => onSelectionChange(prev => ({
                ...prev,
                subclassName: event.target.value,
                featureChoices: {},
                spells: [], cantrips: [], unrestrictedSpells: [], replacementOld: '', replacementNew: '', illusionCantrip: '',
                maneuvers: event.target.value === 'Battle Master' ? prev.maneuvers : [],
              }))}
            >
              <option value="">请选择子职业</option>
              {subclassPlan.subclassOptions.map(option => (
                <option key={option.name} value={option.name}>{option.zh || subclassLabel(option.name, plan.classKey)}</option>
              ))}
            </select>
          </label>
          <LevelUpOptionDetail option={selectedSubclass} />
        </div>
      )}

      <SubclassChoiceFields choices={featureChoices} value={selections.featureChoices}
        onChange={featureChoices => onSelectionChange(prev => ({ ...prev, featureChoices }))} />

      {hasFightingStyleChoices && (
        <div className="character-sheet-level-up-field">
          <label className="character-sheet-level-up-label">
            战斗风格
            <select
              className="character-sheet-level-up-select"
              aria-label="选择战斗风格"
              value={selections.fightingStyleName}
              onChange={(event) => onSelectionChange(prev => ({
                ...prev,
                fightingStyleName: event.target.value,
              }))}
            >
              <option value="">请选择战斗风格</option>
              {fightingStylePlan.styleOptions.map(style => (
                <option key={style.name} value={style.name}>
                  {style.zh || FIGHTING_STYLES_ZH[style.name] || style.name}
                </option>
              ))}
            </select>
          </label>
          <LevelUpOptionDetail option={selectedFightingStyle} />
        </div>
      )}

      <MetamagicChoices plan={metamagic} options={metamagicOptions} disabled={busy || blocked}
        onChange={metamagic => onSelectionChange(prev => ({ ...prev, metamagic }))} />
      <PactTomeChoices plan={tomePlan} disabled={busy || blocked}
        onChange={tomeCantrips => onSelectionChange(prev => ({ ...prev, tomeCantrips }))} />
      <IllusionCantripChoice plan={illusionPlan} disabled={busy || blocked}
        onChange={illusionCantrip => onSelectionChange(prev => ({ ...prev, illusionCantrip }))} />
      <MagicalSecretsChoices plan={secretsPlan} disabled={busy || blocked}
        onChange={magicalSecrets => onSelectionChange(prev => ({ ...prev, magicalSecrets }))} />
      {hasManeuverChoices && (
        <LevelUpChoiceGroup
          title={`战技 ${selectedManeuverCount}/${maneuverPlan.requiredChoices}`}
          values={maneuverPlan.maneuverOptions}
          selected={selections.maneuvers}
          onToggle={(value) => onToggleManeuver(value, maneuverPlan.requiredChoices)}
          labelPrefix="习得战技"
        />
      )}

      {maneuverPlan?.canReplace && <div className="character-sheet-level-up-field">
        <label className="character-sheet-level-up-label">替换一项已学战技（可选）
          <select className="character-sheet-level-up-select" aria-label="替换的旧战技"
            value={selections.maneuverReplacementOld || ''}
            onChange={event => onSelectionChange(prev => ({ ...prev, maneuverReplacementOld: event.target.value, maneuverReplacementNew: '' }))}>
            <option value="">保留全部已学战技</option>
            {maneuverPlan.replacementKnownOptions.map(option => <option key={option.id} value={option.id}>{option.name || option.id}</option>)}
          </select>
        </label>
        {selections.maneuverReplacementOld && <label className="character-sheet-level-up-label">替换为
          <select className="character-sheet-level-up-select" aria-label="替换的新战技"
            value={selections.maneuverReplacementNew || ''}
            onChange={event => onSelectionChange(prev => ({ ...prev, maneuverReplacementNew: event.target.value }))}>
            <option value="">选择尚未学会的战技</option>
            {maneuverReplacementOptions.map(option => <option key={option.id} value={option.id}>{option.name || option.id}</option>)}
          </select>
        </label>}
      </div>}

      {hasAbilityChoices && (
        <div className="character-sheet-level-up-asi-group">
          <p className="character-sheet-level-up-asi-title">
            属性值提升 {selectedAbilityTotal}/{abilityPlan.abilityCapacity}
          </p>
          <div
            className="character-sheet-level-up-asi-grid"
            role="list"
            aria-label={`属性值提升 ${selectedAbilityTotal}/${abilityPlan.abilityCapacity}`}
          >
            {Object.entries(ABILITY_LABELS).map(([ability, label]) => {
              const option = abilityPlan.abilityOptions?.[ability] || { score: 10, maxIncrease: 0 }
              const selected = Number(selections.abilityIncreases?.[ability] || 0)
              const canIncrease = selected < option.maxIncrease && selectedAbilityTotal < abilityPlan.abilityCapacity
              return (
                <div
                  key={ability}
                  className="character-sheet-level-up-asi-card"
                  role="listitem"
                  aria-label={`${label.zh} ${option.score} 至 ${option.score + selected}，已分配 ${selected}`}
                >
                  <div className="character-sheet-level-up-asi-copy">
                    <p className="character-sheet-level-up-asi-label">
                      {label.zh}
                    </p>
                    <p className="character-sheet-level-up-asi-projection">
                      {option.score} → {option.score + selected}
                    </p>
                  </div>
                  <div className="character-sheet-level-up-asi-controls">
                    <button
                      type="button"
                      aria-label={`减少${label.zh}`}
                      className="btn-ghost character-sheet-level-up-asi-stepper"
                      onClick={() => onAdjustAbility(ability, -1)}
                      disabled={selected <= 0}
                    >
                      -
                    </button>
                    <span className="character-sheet-level-up-asi-count">
                      {selected}
                    </span>
                    <button
                      type="button"
                      aria-label={`提高${label.zh}`}
                      className="btn-ghost character-sheet-level-up-asi-stepper"
                      onClick={() => onAdjustAbility(ability, 1)}
                      disabled={!canIncrease}
                    >
                      +
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {hasFeatChoices && (
        <div className="character-sheet-level-up-field character-sheet-level-up-feat-field">
          <label className="character-sheet-level-up-label">
            专长
            <select
              className="character-sheet-level-up-select"
              aria-label="选择专长"
              value={selections.featName}
              onChange={(event) => {
                const magicInitiateChoice = featRequiresMagicInitiateChoices({ name: event.target.value })
                  ? buildDefaultMagicInitiateChoice(featPlan?.magicInitiateSpellOptions || {})
                  : { spellcasting_class: '', cantrips: [], spell: '' }
                onSelectionChange(prev => ({
                  ...prev,
                  featName: event.target.value,
                  featAbility: featRequiresAbilityChoice({ name: event.target.value })
                    ? FEAT_ABILITY_OPTIONS[0].value
                    : '',
                  magicInitiateClass: magicInitiateChoice.spellcasting_class,
                  magicInitiateCantrips: magicInitiateChoice.cantrips,
                  magicInitiateSpell: magicInitiateChoice.spell,
                  artificerInitiate: {},
                  abilityIncreases: {},
                }))
              }}
            >
              <option value="">不选择专长</option>
              {featPlan.featOptions.map(feat => (
                <option key={feat.name} value={feat.name} disabled={Boolean(feat.unavailableReason)}>
                  {feat.zh || feat.name}
                  {feat.unavailableReason ? ` (${feat.unavailableReason})` : ''}
                </option>
              ))}
            </select>
          </label>
          {selectedFeat?.prereq && (
            <p className="character-sheet-level-up-feat-note character-sheet-level-up-feat-note-prereq">
              先决条件：{selectedFeat.prereq}
            </p>
          )}
          {selectedFeat?.unavailableReason && (
            <p className="character-sheet-level-up-feat-note character-sheet-level-up-feat-note-error">
              {selectedFeat.unavailableReason}
            </p>
          )}
          {selectedFeatRequiresAbility && (
            <label className="character-sheet-level-up-label character-sheet-level-up-feat-ability-label">
              属性
              <select
                className="character-sheet-level-up-select"
                aria-label="专长关联属性"
                value={normalizeFeatAbility(selections.featAbility)}
                onChange={(event) => onSelectionChange(prev => ({
                  ...prev,
                  featAbility: event.target.value,
                }))}
              >
                {FEAT_ABILITY_OPTIONS.map(option => (
                  <option key={option.value} value={option.value}>{ABILITY_ZH[option.value] || option.label}</option>
                ))}
              </select>
            </label>
          )}
          {selectedFeatRequiresArtificerInitiate && (
            <>
              <ArtificerInitiateChoiceFields
                value={selections.artificerInitiate}
                options={featPlan?.artificerInitiateOptions}
                onChange={choice => onSelectionChange(prev => ({ ...prev, artificerInitiate: choice }))}
                selectClassName="character-sheet-level-up-select"
              />
              {artificerInitiateFailure && (
                <p className="character-sheet-level-up-feat-note character-sheet-level-up-feat-note-error">
                  {artificerInitiateFailure}
                </p>
              )}
            </>
          )}
          {selectedFeatRequiresMagicInitiate && (
            <>
              <MagicInitiateChoiceFields
                value={{
                  spellcasting_class: selections.magicInitiateClass,
                  cantrips: selections.magicInitiateCantrips,
                  spell: selections.magicInitiateSpell,
                }}
                options={featPlan?.magicInitiateSpellOptions || {}}
                onChange={(choice) => onSelectionChange(prev => ({
                  ...prev,
                  magicInitiateClass: choice.spellcasting_class,
                  magicInitiateCantrips: choice.cantrips,
                  magicInitiateSpell: choice.spell,
                }))}
                selectClassName="character-sheet-level-up-select"
              />
              {selectedFeatMagicInitiateFailure && (
                <p className="character-sheet-level-up-feat-note character-sheet-level-up-feat-note-error character-sheet-level-up-magic-initiate-error">
                  {selectedFeatMagicInitiateFailure}
                </p>
              )}
            </>
          )}
          {selectedFeat?.desc && (
            <p className="character-sheet-level-up-feat-note character-sheet-level-up-feat-note-desc">
              {selectedFeat.desc}
            </p>
          )}
        </div>
      )}

      <GrantedSubclassSpells spells={spellPlan?.rangerGrants || []} label="升级额外学会的法术" />
      {hasSpellChoices && (
        <LevelUpChoiceGroup
          title={`法术 ${selectedSpellCount}/${spellPlan.spellCapacity}`}
          values={spellPlan.spellOptions}
          selected={selections.spells}
          onToggle={(value) => onToggleChoice('spell', value, spellPlan.spellCapacity)}
          labelPrefix="习得"
        />
      )}

      {hasCantripChoices && (
        <LevelUpChoiceGroup
          title={`戏法 ${selectedCantripCount}/${spellPlan.cantripCapacity}`}
          values={spellPlan.cantripOptions}
          selected={selections.cantrips}
          onToggle={(value) => onToggleChoice('cantrip', value, spellPlan.cantripCapacity)}
          labelPrefix="习得戏法"
        />
      )}

      <ThirdCasterSpellChoices plan={spellPlan?.thirdCaster} details={spellPlan?.thirdCasterDetails}
        spells={selections.spells} value={selections.unrestrictedSpells}
        onChange={unrestrictedSpells => onSelectionChange(prev => ({ ...prev, unrestrictedSpells }))} />

      {hasReplacementChoices && (
        <div className="character-sheet-level-up-replacement-grid">
          <label className="character-sheet-level-up-label character-sheet-level-up-replacement-label">
            替换已知法术
            <select
              className="character-sheet-level-up-select"
              aria-label="替换已知法术"
              value={selections.replacementOld}
              onChange={(event) => onSelectionChange(prev => ({
                ...prev,
                replacementOld: event.target.value,
                replacementNew: '',
              }))}
            >
              <option value="">保留现有法术</option>
              {spellPlan.replacementKnownOptions.map(spell => (
                <option key={spell} value={spell}>{spellPlan.replacementLabels?.[spell] || spell}</option>
              ))}
            </select>
          </label>
          <label className="character-sheet-level-up-label character-sheet-level-up-replacement-label">
            替换后的法术
            <select
              className="character-sheet-level-up-select"
              aria-label="替换后的法术"
              value={selections.replacementNew}
              onChange={(event) => onSelectionChange(prev => ({
                ...prev,
                replacementNew: event.target.value,
              }))}
              disabled={!selections.replacementOld}
            >
              <option value="">请选择新法术</option>
              {replacementNewOptions.map(spell => (
                <option key={spell} value={spell}>{spell}</option>
              ))}
            </select>
          </label>
        </div>
      )}

      {notice && (
        <p role="status" className="character-sheet-level-up-status">
          {notice}
        </p>
      )}
    </section>
  )
}

function LevelUpOptionDetail({ option }) {
  const description = levelUpOptionDescription(option)
  if (!description) return null
  return (
    <p className="character-sheet-level-up-option-detail">
      {description}
    </p>
  )
}

function LevelUpChoiceGroup({ title, values, selected, onToggle, labelPrefix }) {
  const items = (values || [])
    .map(option => {
      const value = levelUpChoiceValue(option)
      return {
        value,
        label: levelUpOptionLabel(option, value),
        description: levelUpOptionDescription(option),
      }
    })
    .filter(item => item.value)

  return (
    <div className="character-sheet-level-up-choice-group">
      <p className="character-sheet-level-up-choice-title">
        {title}
      </p>
      <div className="character-sheet-level-up-choice-list" role="list" aria-label={title}>
        {items.map(item => (
          <label
            key={item.value}
            className={`character-sheet-level-up-choice${item.description ? ' has-description' : ''}`}
            data-selected={selected.includes(item.value) ? 'true' : 'false'}
            role="listitem"
            aria-label={item.label}
          >
            <span className="character-sheet-level-up-choice-control">
              <input
                aria-label={`${labelPrefix} ${item.label}`}
                type="checkbox"
                checked={selected.includes(item.value)}
                onChange={() => onToggle(item.value)}
              />
              <span className="character-sheet-level-up-choice-label">{item.label}</span>
            </span>
            {item.description && (
              <span className="character-sheet-level-up-choice-description">
                {item.description}
              </span>
            )}
          </label>
        ))}
      </div>
    </div>
  )
}

function SectionTitle({ children }) {
  return (
    <p className="character-sheet-section-title">
      {children}
    </p>
  )
}

function FeatureTag({ label, value, tone = 'gold' }) {
  return (
    <div
      className="character-sheet-feature-row"
      data-tone={tone}
      role="listitem"
      aria-label={`${label} ${value}`}
    >
      <span className="character-sheet-feature-label">{label}:</span>
      <span className="character-sheet-feature-value">
        {value}
      </span>
    </div>
  )
}
