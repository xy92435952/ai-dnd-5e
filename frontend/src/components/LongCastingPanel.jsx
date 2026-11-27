import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { gameApi } from '../api/client'
import { formatCounterspellCheckResult, formatCounterspellCheckRoll, isCounterspellCheck, spellReactionOptionKey } from '../utils/combatReactionPrompt'
import './LongCastingPanel.css'

const subscribe = callback => {
  window.addEventListener('long-casting-change', callback)
  return () => window.removeEventListener('long-casting-change', callback)
}
const pendingIsTouch = raw => {
  try { return ['touch', 'search'].includes(JSON.parse(raw)?.operation) } catch { return false }
}
const stopReasons = {
  cancelled: '已停止施法，已经经过的时间和使用的资源保留。',
  counterspelled: '施法被反制，物品尚未修复。',
  missed_casting_turn: '上一回合未继续施法，需要重新开始。',
  concentration_ended: '专注已结束，需要重新开始施法。',
  spell_state_changed: '目标、材料或施法条件已变化，本次施法中断。',
  armor_proficiency_lost: '穿戴装备的施法资格已失效，本次施法中断。请检查护甲或盾牌，再重新开始；已耗时间和资源保留。',
}

export default function LongCastingPanel({ sessionId, characterId, userId, revision, disabled = false, onChanged }) {
  const [view, setView] = useState(null)
  const [error, setError] = useState('')
  const [touchResult, setTouchResult] = useState(null)
  const touchScope = `${userId}:${sessionId}:${characterId}`
  const [busy, setBusy] = useState(false)
  const [selected, setSelected] = useState('')
  const [searchDirection, setSearchDirection] = useState('here')
  const [metamagicChoice, setMetamagicChoice] = useState(null)
  const [sourceChoice, setSourceChoice] = useState(null)
  const learningSource = sourceChoice?.characterId === characterId ? sourceChoice.id : ''
  const metamagic = metamagicChoice?.characterId === characterId ? metamagicChoice.option : ''
  const panel = useRef(null)
  const sequence = useRef(0), alive = useRef(true), inFlight = useRef(false)
  const changed = useRef(onChanged)
  changed.current = onChanged
  const pending = useSyncExternalStore(subscribe,
    () => gameApi.pendingLongCasting?.(sessionId, characterId, userId) || null)
  const acceptView = useCallback(fresh => setView(previous => previous && fresh &&
    Number(previous.session_revision) > Number(fresh.session_revision) ? previous : fresh), [])
  const refresh = useCallback(async (offset = 0) => {
    const token = ++sequence.current
    try {
      const fresh = await gameApi.longCastingView(sessionId, characterId, offset, metamagic, learningSource)
      if (alive.current && token === sequence.current) {
        acceptView(fresh)
        setError('')
      }
    } catch (problem) {
      if (alive.current && token === sequence.current) {
        if ([403, 404].includes(problem.status)) setView(null)
        setError(problem.message)
      }
    }
  }, [sessionId, characterId, acceptView, metamagic, learningSource])
  useEffect(() => {
    alive.current = true
    if (sessionId && characterId && userId) refresh()
    return () => { alive.current = false; sequence.current += 1 }
  }, [sessionId, characterId, userId, revision, refresh])

  useEffect(() => {
    const open = event => {
      if (event.detail?.characterId !== characterId || !panel.current) return
      panel.current.open = true
      panel.current.scrollIntoView?.({ block: 'center' })
      panel.current.querySelector('summary')?.focus()
    }
    window.addEventListener('open-long-casting', open)
    return () => window.removeEventListener('open-long-casting', open)
  }, [characterId])

  async function execute(operation, intent) {
    if (inFlight.current || disabled) return
    inFlight.current = true
    setBusy(true)
    setError('')
    sequence.current += 1
    try {
      const response = operation
        ? await gameApi.longCastingCommand(sessionId, characterId, userId, operation, intent)
        : await gameApi.recoverLongCasting(sessionId, characterId, userId)
      if (!alive.current) return
      acceptView(response.view)
      const result = response.result
      setTouchResult({ scope: touchScope,
        message: [result?.narration, formatCounterspellCheckResult(result?.counterspell_check)].filter(Boolean).join(' ') })
      setSelected('')
      setMetamagicChoice({ characterId, option: response.view?.metamagic || '' })
      setSourceChoice({ characterId, id: response.view?.learning_source || '' })
      await changed.current?.()
    } catch (problem) {
      if (alive.current) {
        setError(problem.message)
        // A definite rejection clears the stored command, then needs a fresh
        // target/clock view. An uncertain response keeps the original retry.
        if (problem.status >= 400 && problem.status < 500 && ![408, 429].includes(problem.status)) {
          await refresh()
          if (alive.current) setError(problem.message)
        }
      }
    } finally {
      inFlight.current = false
      if (alive.current) setBusy(false)
    }
  }

  const message = touchResult?.scope === touchScope ? touchResult.message : ''
  if (!characterId || !userId || (!view?.known && !view?.casting && !view?.reaction && !pending && !error && !message)) return null
  const reaction = view?.reaction
  const counterCheck = isCounterspellCheck(reaction?.type)
  const cutting = reaction?.type === 'cutting_words_counterspell_check'
  const casting = view?.casting
  const active = casting && (['casting', 'ready'].includes(casting.phase) || casting.awaiting_reaction)
  const target = view?.targets?.find(item => JSON.stringify(item.target) === selected)
  const blocked = disabled || busy || Boolean(pending)
  const react = (reactionType, option = {}) => execute('reaction', {
    casting_id: reaction.casting_id, pending_reaction_id: reaction.pending_reaction_id,
    expected_world_tick: reaction.expected_world_tick, reaction_type: reactionType,
    spell_slot_level: option.spell_slot_level ?? null,
    ...(reactionType === 'counterspell' && option.metamagic === 'subtle' ? { metamagic: option.metamagic } : {}),
    ...(counterCheck ? { target_id: reaction.target_id } : {}),
  })
  return <details ref={panel} className="long-casting-panel panel" open={Boolean(casting) || Boolean(reaction) || Boolean(pending) || Boolean(message) || undefined}>
    <summary>{reaction ? '施法反应 · 等待你的选择' : message && !view?.known && !casting ? '施法结果' : `修复术${active ? ` · ${casting.credited_rounds}/${casting.required_rounds} 轮` : ' · 修补物品'}`}</summary>
    <div className="long-casting-content">
      {(view?.known || casting) && <p>修补可触及物件的一处破损，不恢复生命或魔力。施法需要 1 分钟及专注，开始会结束原有专注。</p>}
      {casting?.metamagic && <p>{active ? '' : '上次施法：'}{casting.metamagic === 'distant' ? '远程法术 · 30尺' : '精妙法术 · 无言语/姿势，仍需材料'}；已支付 {casting.sorcery_points_paid} 点术法点{active ? '，续行不重复支付。' : '。'}</p>}
      {casting?.learning_source_label && <p>{active ? '本次' : '上次'}施法来源：{casting.learning_source_label}</p>}
        {active && casting?.touch_confirmed && <p>已确认触及的原物件，看不见时仍可继续。普通步行全程保持触及时会保留接触；远离、跳跃、被移动或目标移位后，需要重新定位。</p>}
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      {pending && <div role="status">
        上次操作尚未确认。取回原结果不会重复消耗动作或时间。
        <button type="button" className="btn-gold" disabled={disabled || busy} onClick={() => execute()}>{pendingIsTouch(pending) ? '取回检查结果' : '取回施法结果'}</button>
      </div>}
      {reaction && <section aria-label={cutting ? '反制检定：切割之语' : '探索反制选择'}>
        <p>{reaction.context}</p>
        <p>{counterCheck ? formatCounterspellCheckRoll(reaction.check_roll)
          : '选择反制方式和环位。反制不会额外推进时间。'}</p>
        <div className="long-casting-actions">
          {reaction.options.map(option => <button type="button" className="btn-gold"
            key={counterCheck ? option.type : spellReactionOptionKey(option, 'counterspell')}
            disabled={blocked} onClick={() => react(option.type || 'counterspell', option)}>
            {option.label}{option.cost && ` · ${option.cost}`}{option.effect && ` · ${option.effect}`}
          </button>)}
          <button type="button" className="btn-ghost" disabled={blocked}
            onClick={() => react('decline')}>{cutting ? '不使用切割之语' : counterCheck ? '保留原检定' : '放弃本次反制'}</button>
        </div>
      </section>}
      {!reaction && view?.reaction_actor_id && <p role="status">有角色正在选择是否反制。请切换至该角色，或等待其操作者处理。</p>}
      {casting?.phase === 'completed' && <p role="status">已修复{casting.target_name || '所选物件'}的一处破损。</p>}
      {casting?.phase === 'interrupted' && <p role="status">{stopReasons[casting.interruption_reason] || '本次施法已中断，已耗时间保留。'}</p>}
      {active ? <>
        <progress aria-label="修复术施法进度" value={casting.credited_rounds} max={casting.required_rounds} />
        <p role="status">已完成 {casting.credited_rounds}/{casting.required_rounds} 轮。
          {casting.awaiting_reaction ? '等待反制选择。' : casting.interruption_reason ? `${casting.interruption_reason === 'armor_proficiency_lost' ? '穿戴装备的施法资格' : casting.interruption_reason === 'learning_source_lost' ? '原学习来源' : '原专注'}已失效，确认后结束本次施法，不消耗新动作或时间。` : view.clock.mode === 'combat' ? '每个自己的回合需要一个完整动作。' : '继续施法会推进队伍的游戏时间。'}</p>
        {view.continue_disabled_reason && <p>{view.continue_disabled_reason}</p>}
        <div className="long-casting-actions">
          <button type="button" className="btn-gold" disabled={blocked || Boolean(view.continue_disabled_reason) || casting.awaiting_reaction}
            onClick={() => execute('continue', { casting_id: casting.casting_id })}>
            {casting.interruption_reason ? '确认施法结束' : casting.phase === 'ready' ? '确认修复结果' : `继续施法（${view.clock.mode === 'combat' ? '动作' : '6 秒'}）`}
          </button>
          <button type="button" className="btn-ghost" disabled={blocked}
            onClick={() => execute('cancel', { casting_id: casting.casting_id })}>停止施法</button>
        </div>
      </> : view?.known ? <>
        {view?.learning_source_options?.length > 0 && <label>施法来源
          <select aria-label="修复术学习来源" disabled={blocked} value={learningSource}
            onChange={event => { setSourceChoice({ characterId, id: event.target.value }); setSelected('') }}>
            <option value="">默认 · {view.learning_source_options[0].label}</option>
            {view.learning_source_options.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
          </select>
          <small>本次施法使用该来源的法器资格，开始后不能切换来源。</small>
        </label>}
        {view?.metamagic_options?.length > 0 && <label>超魔 · 剩余 {view.sorcery_points} 点术法点
          <select aria-label="修复术超魔" disabled={blocked} value={metamagic}
            onChange={event => { setMetamagicChoice({ characterId, option: event.target.value }); setSelected('') }}>
            <option value="">普通施法 · 触及</option>
            {view.metamagic_options.map(option => <option key={option.id} value={option.id}>{option.label} · 1 点</option>)}
          </select>
        </label>}
        {metamagic && <p>{metamagic === 'distant' ? '范围30尺，仍须有通路并提供全部成分。' : '无需言语与姿势；材料仍须有效取用，施法仍可能被反制。'}首次施法动作生效时支付1点，中断不退还。</p>}
        <fieldset disabled={blocked}>
          <legend>选择要修补的破损</legend>
          {(view?.targets || []).map(item => <label key={JSON.stringify(item.target)}>
            <input type="radio" name={`mending-${characterId}`} checked={selected === JSON.stringify(item.target)}
              onChange={() => setSelected(JSON.stringify(item.target))} />
            <span><strong>{item.name}</strong><small>{item.description}</small>{item.touch_prepared && <small>已触摸确认，保持接触时可盲触施法。</small>}</span>
          </label>)}
        </fieldset>
        {!view?.targets?.length && <p>当前没有可修补的目标。需要能定位、可触及、部件齐全且各方向不超过 1 尺的明确破损。看不见时，可先请同伴把物品交给你，再从自己的物品中选择。</p>}
        {view?.next_offset != null && <button type="button" disabled={blocked} onClick={() => refresh(view.next_offset)}>下一页目标</button>}
        {view?.start_disabled_reason && <p>{view.start_disabled_reason}</p>}
        {view?.touch_disabled_reason && <p>{view.touch_disabled_reason}</p>}
        <button type="button" className="btn-ghost" disabled={blocked || !target || Boolean(view?.touch_disabled_reason) || metamagic === 'distant'}
          onClick={() => execute('touch', { target: target.target })}>触摸确认破损（{view.clock.mode === 'combat' ? '动作' : '6 秒'}）</button>
        {metamagic === 'distant' && <small>触摸检查需要实际触及；切换普通或精妙施法，可查看近处的检查目标。</small>}
        <small>可先检查已定位的物件，再施法。步行全程保持触及时会保留接触；远离、跳跃、被移动、目标移位或转交后需重新确认。不会搜索隐藏物件。</small>
        <details>
          <summary>看不见目标？摸索身边物件</summary>
          <p>检查所选方向的一格，不移动；摸到物件后才显示可修补的破损。不会打开容器或直接揭露藏匿目标。</p>
          <label>摸索方向
            <select aria-label="摸索方向" value={searchDirection} disabled={blocked}
              onChange={event => setSearchDirection(event.target.value)}>
              {Object.entries({here:'当前位置',north:'北侧一格',northeast:'东北一格',east:'东侧一格',southeast:'东南一格',south:'南侧一格',southwest:'西南一格',west:'西侧一格',northwest:'西北一格'})
                .map(([value,label]) => <option value={value} key={value}>{label}</option>)}
            </select>
          </label>
          {view?.search_disabled_reason && <p>{view.search_disabled_reason}</p>}
          <button type="button" className="btn-ghost" disabled={blocked || Boolean(view?.search_disabled_reason)}
            onClick={() => execute('search', {direction:searchDirection})}>摸索所选位置（{view.clock.mode === 'combat' ? '动作' : '6 秒'}）</button>
        </details>
        <button type="button" className="btn-gold" disabled={blocked || !target || Boolean(view?.start_disabled_reason) || (view?.metamagic || '') !== metamagic || (view?.learning_source || '') !== learningSource}
          onClick={() => execute('start', { spell_name: '5e_2014:spell:mending', target: target.target,
            ...(metamagic ? { metamagic } : {}), ...(learningSource ? { learning_source: learningSource } : {}) })}>开始修复术</button>
      </> : null}
      <button type="button" className="btn-ghost" disabled={busy} onClick={() => refresh()}>刷新施法状态</button>
    </div>
  </details>
}
