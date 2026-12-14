import { useEffect, useRef, useState } from 'react'
import { charactersApi } from '../../api/client'
import { ABILITY_ZH, CLASS_INFO } from '../../data/dnd5e'
import { getClassEnKey } from '../../utils/characterCreate'
import EntityMedallion from '../EntityMedallion'
import '../../styles/soul-mirror.css'

const questions = [
  ['instinct', '门被踹开时，你的手先伸向哪里？', {
    frontline_shield: '举盾迎敌', shadow_precision: '暗处的弓刃', arcane_weaver: '指尖的秘法', divine_or_silver_tongue: '圣徽或琴弦',
  }],
  ['inner_voice', '人群忽然安静，你听见哪种低语？', {
    insight_perception: '察觉与洞悉', investigation_arcana: '调查与奥秘', history_religion: '历史与宗教', survival_medicine: '求生与医药',
  }],
  ['past_mark', '旅衣之下，你还留着什么？', {
    fallen_noble: '褪色的家徽', exiled_scholar: '放逐的判词', street_survivor: '街巷的旧疤', veteran_watcher: '守夜人的誓言',
  }],
]

function answers(random = false) {
  return Object.fromEntries(questions.map(([key, , options]) => {
    const choices = Object.keys(options)
    return [key, choices[random ? Math.floor(Math.random() * choices.length) : 0]]
  }))
}

function MirrorPortrait({ draft }) {
  const { character_request: hero, preview } = draft
  const subclass = CLASS_INFO[getClassEnKey(hero.char_class)]?.subclasses
    ?.find(item => item.name.toLowerCase() === hero.subclass?.toLowerCase())?.zh || hero.subclass
  return (
    <article className="mirror-portrait" aria-label="英雄预览" aria-live="polite">
      <header>
        <EntityMedallion entity={hero} size="lg" />
        <div><strong>{hero.name} · {preview.archetype_title}</strong>
          <p>{[hero.race, hero.char_class, subclass, hero.level + ' 级'].filter(Boolean).join(' · ')}</p>
        </div>
        <b>HP {preview.hp_max} · AC {preview.ac}</b>
      </header>
      {hero.char_class === '奇械师' && subclass && <p>专精记入人物志，专精能力由主持人裁定。</p>}
      <blockquote>“{hero.catchphrase}”</blockquote>
      <p>{preview.summary}</p>
      <dl>{Object.entries(ABILITY_ZH).map(([key, label]) => (
        <div key={key}><dt>{label}</dt><dd>{preview.final_scores[key]}</dd></div>
      ))}</dl>
      <div className="mirror-echo">✦ 内在回响高光
        {preview.passive_highlights.map(row => <span key={row.skill}>{row.skill_label} · 被动 {row.passive_score}</span>)}
      </div>
      <p>起始装备 · {preview.starting_loadout_summary}</p>
      {preview.spell_summary && <p>法术 · {preview.spell_summary}</p>}
    </article>
  )
}

export default function SoulMirrorQuickBuilder({
  moduleId, roomSessionId, veteranId, autoOpen, partySize, onPartySizeChange,
  onApply, onStart, saving, preferredName, gender,
}) {
  const input = useRef(null)
  const request = useRef(null)
  const [open, setOpen] = useState(autoOpen)
  const [quiz, setQuiz] = useState(() => answers())
  const [concept, setConcept] = useState('')
  const [draft, setDraft] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (autoOpen) input.current?.focus()
    return () => request.current?.abort()
  }, [autoOpen])

  async function consult(randomize) {
    const controller = new AbortController()
    request.current = controller
    const picks = randomize ? answers(true) : quiz
    setQuiz(picks)
    setBusy(true)
    setDraft(null)
    setError('')
    try {
      const response = await charactersApi.quickDraft({
        module_id: moduleId, room_session_id: roomSessionId || undefined,
        concept_prompt: concept.trim(), soul_answers: picks,
        preferred_name: preferredName?.trim() || undefined,
        gender: gender === 'unspecified' ? undefined : gender,
        inherit_from_character_id: veteranId || undefined,
        seed: randomize ? Math.floor(Math.random() * 2147483647) : 0,
      }, controller.signal)
      if (!controller.signal.aborted) setDraft(response)
    } catch (err) {
      if (!controller.signal.aborted) setError(err.message || '铜镜没能映出英雄，请重试。')
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function start() {
    setError('')
    try {
      await onStart(draft)
    } catch (err) {
      setError(err.message || '开团未完成，请重试。')
    }
  }

  return (
    <section className="soul-mirror" aria-label="酒馆铜镜">
      <button className="mirror-cover" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span>✦ 酒馆铜镜</span><span>灵魂三问 · 一句话极速建卡 {open ? '▴' : '▾'}</span>
      </button>
      {open && <fieldset disabled={saving || busy}>
        <label>一句话描绘你的英雄
          <textarea rows={2} ref={input} value={concept} maxLength={300}
            placeholder="比如，一位怕黑却手极稳的精灵神射手。也可以只回答三问。"
            onChange={event => { setConcept(event.target.value); setDraft(null) }} />
        </label>
        {questions.map(([key, question, choices], index) => (
          <div className="mirror-question" role="group" aria-label={question} key={key}>
            <span>0{index + 1} · {question}</span>
            {Object.entries(choices).map(([value, label]) => <button type="button" key={value}
              aria-pressed={quiz[key] === value} onClick={() => { setQuiz({ ...quiz, [key]: value }); setDraft(null) }}>
              {label}
            </button>)}
          </div>
        ))}
        <div className="mirror-actions">
          <button type="button" className="btn-ghost" onClick={() => consult(true)}>🎲 随机命定</button>
          <button type="button" className="btn-gold" onClick={() => consult(false)}>
            {busy ? '铜镜映照中…' : '✦ 凝视铜镜生成英雄 ✦'}
          </button>
        </div>
        {draft && <>
          <MirrorPortrait draft={draft} />
          {!roomSessionId && <label>同行人数（含自己）
            <select value={partySize} onChange={event => onPartySizeChange(Number(event.target.value))}>
              {[1, 2, 3, 4].map(size => <option key={size} value={size}>{size === 1 ? '独自冒险' : size + ' 人队伍'}</option>)}
            </select>
          </label>}
          <div className="mirror-actions">
            <button type="button" className="btn-ghost" onClick={() => { onApply(draft); setOpen(false) }}>载入下方表单微调细节</button>
            <button type="button" className="btn-gold" onClick={start}>
              {saving ? '铸造中…' : roomSessionId ? '✦ 一键铸造并入座房间 ✦' : '✦ 一键铸造并立刻开团 ✦'}
            </button>
          </div>
        </>}
        {error && <p role="alert">{error}</p>}
      </fieldset>}
    </section>
  )
}
