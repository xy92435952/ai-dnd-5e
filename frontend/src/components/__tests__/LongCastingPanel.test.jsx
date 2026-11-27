import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import LongCastingPanel from '../LongCastingPanel'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: {
  longCastingView: vi.fn(), longCastingCommand: vi.fn(), pendingLongCasting: vi.fn(), recoverLongCasting: vi.fn(),
} }))
const target = { item_id: 'key', break_id: 'split' }
const idle = { known: true, character_id: 'hero', session_revision: 0,
  clock: { mode: 'exploration', expected_world_tick: 0 },
  targets: [{ target, name: '折断的钥匙', description: '钥匙柄的一处裂口' }], casting: null }
const progress = { ...idle, session_revision: 1, targets: [], casting: {
  casting_id: 'cast-1', spell_name: '修复术', phase: 'casting', credited_rounds: 4, required_rounds: 10, awaiting_reaction: false,
} }
const props = { sessionId: 'save', characterId: 'hero', userId: 'user', revision: 0 }
beforeEach(() => {
  vi.resetAllMocks()
  gameApi.longCastingView.mockResolvedValue(idle)
  gameApi.pendingLongCasting.mockReturnValue(null)
})

it('searches an explicit direction when no visible repair target exists', async () => {
  gameApi.longCastingView.mockResolvedValue({...idle,targets:[],start_disabled_reason:'材料未就绪'})
  gameApi.longCastingCommand.mockResolvedValue({result:{narration:'已摸到折断的钥匙。'},
    view:{...idle,session_revision:1,targets:[{...idle.targets[0],touch_prepared:true}]}})
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  fireEvent.click(screen.getByText('看不见目标？摸索身边物件'))
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('摸索方向'),{target:{value:'east'}})
  fireEvent.click(screen.getByRole('button',{name:'摸索所选位置（6 秒）'}))
  await waitFor(()=>expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save','hero','user','search',{direction:'east'}))
  expect(await screen.findByText('已摸到折断的钥匙。')).toBeVisible()
  expect(screen.getByText('已触摸确认，保持接触时可盲触施法。')).toBeVisible()
})

it('explains missing geometry without allowing a paid search', async () => {
  gameApi.longCastingView.mockResolvedValue({...idle,search_disabled_reason:'当前没有可信的站位。'})
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  fireEvent.click(screen.getByText('看不见目标？摸索身边物件'))
  expect(screen.getByText('当前没有可信的站位。')).toBeVisible()
  expect(screen.getByRole('button',{name:'摸索所选位置（6 秒）'})).toBeDisabled()
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
})

it('offers recovery for an uncertain search without submitting on mount', async () => {
  gameApi.pendingLongCasting.mockReturnValue(JSON.stringify({operation:'search',body:{request_id:'same',direction:'west'}}))
  gameApi.recoverLongCasting.mockResolvedValue({view:idle,result:{narration:'已取回原摸索结果。'}})
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByRole('button',{name:'取回检查结果'}))
  await waitFor(()=>expect(gameApi.recoverLongCasting).toHaveBeenCalledWith('save','hero','user'))
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
})

it('inspects only after explicit selection even when spell materials are unavailable', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...idle, start_disabled_reason: '材料未就绪' })
  gameApi.longCastingCommand.mockResolvedValue({ result: { narration: '已触摸确认折断的钥匙的破损。' },
    view: { ...idle, session_revision: 1, targets: [{ ...idle.targets[0], touch_prepared: true }] } })
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: '触摸确认破损（6 秒）' })).toBeDisabled()
  fireEvent.click(screen.getByRole('radio'))
  expect(screen.getByRole('button', { name: '开始修复术' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '触摸确认破损（6 秒）' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'touch', { target }))
  expect(await screen.findByText('已触摸确认，保持接触时可盲触施法。')).toBeVisible()
  expect(screen.getByText('已触摸确认折断的钥匙的破损。')).toBeVisible()
  expect(screen.getByText('已触摸确认折断的钥匙的破损。').closest('details')).toHaveAttribute('open')
})

it('recovers an uncertain inspection without triggering a new touch on mount', async () => {
  gameApi.pendingLongCasting.mockReturnValue(JSON.stringify({ operation: 'touch', body: { request_id: 'original' } }))
  gameApi.recoverLongCasting.mockResolvedValue({ view: idle, result: { narration: '已取回检查结果。' } })
  render(<LongCastingPanel {...props} />)
  expect(await screen.findByRole('button', { name: '取回检查结果' })).toBeEnabled()
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '取回检查结果' }))
  await waitFor(() => expect(gameApi.recoverLongCasting).toHaveBeenCalledWith('save', 'hero', 'user'))
})

it('explains confirmed touch without exposing private contact positions', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...progress, casting: { ...progress.casting, touch_confirmed: true } })
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 4/10 轮'))
  expect(await screen.findByText(/已确认触及的原物件/)).toHaveTextContent('看不见时仍可继续')
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
})

it('waits for the selected range preview and sends exactly that learned option', async () => {
  const options = [{ id: 'distant', label: '远程法术' }, { id: 'subtle', label: '精妙法术' }]
  let resolvePreview
  gameApi.longCastingView.mockImplementation((_s, _c, _o, option) => option
    ? new Promise(resolve => { resolvePreview = resolve }) : Promise.resolve({ ...idle, metamagic_options: options, sorcery_points: 1 }))
  gameApi.longCastingCommand.mockResolvedValue({ view: { ...progress,
    casting: { ...progress.casting, metamagic: 'distant', sorcery_points_paid: 1 } } })
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  fireEvent.change(screen.getByRole('combobox', { name: '修复术超魔' }), { target: { value: 'distant' } })
  expect(screen.getByRole('button', { name: '开始修复术' })).toBeDisabled()
  await waitFor(() => expect(gameApi.longCastingView).toHaveBeenLastCalledWith('save', 'hero', 0, 'distant', ''))
  await act(async () => resolvePreview({ ...idle, metamagic: 'distant', metamagic_options: options, sorcery_points: 1 }))
  fireEvent.click(screen.getByRole('radio'))
  fireEvent.click(screen.getByRole('button', { name: '开始修复术' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'start', {
    spell_name: '5e_2014:spell:mending', target, metamagic: 'distant',
  }))
  expect(await screen.findByText(/已支付 1 点术法点/)).toHaveTextContent('续行不重复支付')
})

it('explains subtle material requirements and preserves server rejection before a new cast', async () => {
  gameApi.longCastingView.mockImplementation(async (_s, _c, _o, option) => ({ ...idle,
    metamagic: option || null, metamagic_options: [{ id: 'subtle', label: '精妙法术' }], sorcery_points: 0,
    start_disabled_reason: option ? '需要1点术法点' : '此法术需要言语成分' }))
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  fireEvent.change(screen.getByRole('combobox', { name: '修复术超魔' }), { target: { value: 'subtle' } })
  await screen.findByText('需要1点术法点')
  expect(screen.getByText(/材料仍须有效取用/)).toHaveTextContent('施法仍可能被反制')
  fireEvent.click(screen.getByRole('radio'))
  expect(screen.getByRole('button', { name: '开始修复术' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '触摸确认破损（6 秒）' })).toBeEnabled()
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
})

const reaction = { casting_id: 'peer-cast', pending_reaction_id: 'choice-1', expected_world_tick: 1,
  context: '有人正在施法，可选择反制。', options: [{ label: '反制法术（3环）', spell_slot_level: 3,
    cost: '反应 + 3环法术位', effect: '自动反制（仍可能被反制）' }] }

it('waits for the selected source preview and sends the original grant with the target', async () => {
  const options = [{ id: 'class:Cleric', label: '职业学习 · 牧师' }, { id: 'magic_initiate:Wizard', label: '魔法学徒 · 法师' }]
  let resolvePreview
  gameApi.longCastingView.mockImplementation((_s, _c, _o, _m, source) => source
    ? new Promise(resolve => { resolvePreview = resolve }) : Promise.resolve({ ...idle, learning_source_options: options }))
  gameApi.longCastingCommand.mockResolvedValue({ view: { ...progress,
    casting: { ...progress.casting, learning_source_label: '魔法学徒 · 法师' } } })
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  fireEvent.change(screen.getByRole('combobox', { name: '修复术学习来源' }), { target: { value: 'magic_initiate:Wizard' } })
  fireEvent.click(screen.getByRole('radio'))
  expect(screen.getByRole('button', { name: '开始修复术' })).toBeDisabled()
  await waitFor(() => expect(gameApi.longCastingView).toHaveBeenLastCalledWith('save', 'hero', 0, '', 'magic_initiate:Wizard'))
  await act(async () => resolvePreview({ ...idle, learning_source: 'magic_initiate:Wizard', learning_source_options: options }))
  fireEvent.click(screen.getByRole('button', { name: '开始修复术' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'start', {
    spell_name: '5e_2014:spell:mending', target, learning_source: 'magic_initiate:Wizard',
  }))
  expect(await screen.findByText('本次施法来源：魔法学徒 · 法师')).toBeInTheDocument()
  expect(screen.queryByRole('combobox', { name: '修复术学习来源' })).not.toBeInTheDocument()
})

it('shows source loss as explicit free confirmation without submitting on mount', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...progress, casting: {
    ...progress.casting, learning_source_label: '魔法学徒 · 法师', interruption_reason: 'learning_source_lost',
  } })
  gameApi.longCastingCommand.mockResolvedValue({ view: { ...idle, casting: { ...progress.casting, phase: 'interrupted' } } })
  render(<LongCastingPanel {...props} />)
  expect(await screen.findByText(/原学习来源已失效/)).toHaveTextContent('不消耗新动作或时间')
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认施法结束' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'continue', { casting_id: 'cast-1' }))
})

it('keeps a server source-specific material rejection visible and prevents casting', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...idle, start_disabled_reason: '所选来源需要磁石或材料包' })
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  fireEvent.click(screen.getByRole('radio'))
  expect(screen.getByRole('button', { name: '开始修复术' })).toBeDisabled()
  expect(screen.getByText('所选来源需要磁石或材料包')).toBeInTheDocument()
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
})

it('explains armor failure and explicitly confirms an old cast without offering another paid step', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...progress, casting: {
    ...progress.casting, interruption_reason: 'armor_proficiency_lost',
  } })
  gameApi.longCastingCommand.mockResolvedValue({ view: { ...idle, session_revision: 2, casting: {
    ...progress.casting, phase: 'interrupted', interruption_reason: 'armor_proficiency_lost',
  }, start_disabled_reason: '没有重甲熟练，不能施法' } })
  render(<LongCastingPanel {...props} />)
  expect(await screen.findByText(/穿戴装备的施法资格已失效，确认后结束/)).toHaveTextContent('不消耗新动作或时间')
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认施法结束' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'continue', { casting_id: 'cast-1' }))
  expect(await screen.findByText(/请检查护甲或盾牌/)).toHaveTextContent('已耗时间和资源保留')
  expect(screen.getByRole('button', { name: '开始修复术' })).toBeDisabled()
})

it('opens and focuses only the requested character panel without spending time', async () => {
  const mounted = render(<LongCastingPanel {...props} />)
  await screen.findByRole('button', { name: '开始修复术' })
  const panel = mounted.container.querySelector('details')
  expect(panel.open).toBe(false)
  act(() => window.dispatchEvent(new CustomEvent('open-long-casting', { detail: { characterId: 'other' } })))
  expect(panel.open).toBe(false)
  act(() => window.dispatchEvent(new CustomEvent('open-long-casting', { detail: { characterId: 'hero' } })))
  expect(panel.open).toBe(true)
  expect(panel.querySelector('summary')).toHaveFocus()
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
})

it('offers a reaction to an observer who does not know Mending without auto-submitting it', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...idle, known: false, targets: [], reaction })
  gameApi.longCastingCommand.mockResolvedValue({ view: { ...idle, known: false, targets: [], reaction: null } })
  render(<LongCastingPanel {...props} />)
  const button = await screen.findByRole('button', { name: /反制法术（3环）/ })
  expect(gameApi.longCastingCommand).not.toHaveBeenCalled()
  expect(screen.queryByText('选择要修补的破损')).not.toBeInTheDocument()
  fireEvent.click(button)
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'reaction', {
    casting_id: 'peer-cast', pending_reaction_id: 'choice-1', expected_world_tick: 1,
    reaction_type: 'counterspell', spell_slot_level: 3,
  }))
})

it('shows both long-casting reaction costs and freezes the selected same-tier Subtle option', async () => {
  const subtle = { ...reaction.options[0], label: '精妙反制法术（3环）', metamagic: 'subtle',
    cost: '反应 + 3环法术位 + 1点术法点', effect: '自动反制' }
  gameApi.longCastingView.mockResolvedValue({ ...idle, known: false, targets: [],
    reaction: { ...reaction, options: [reaction.options[0], subtle] } })
  gameApi.longCastingCommand.mockResolvedValue({ view: idle })
  render(<LongCastingPanel {...props} />)
  const button = await screen.findByRole('button', { name: /^精妙反制法术（3环）/ })
  expect(screen.getByRole('region', { name: '探索反制选择' })).toContainElement(button)
  expect(screen.getByRole('button', { name: /^反制法术（3环）/ })).toBeEnabled()
  expect(button).toHaveTextContent(subtle.cost)
  expect(button).toHaveTextContent(subtle.effect)
  fireEvent.click(button)
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', 'reaction', {
    casting_id: 'peer-cast', pending_reaction_id: 'choice-1', expected_world_tick: 1,
    reaction_type: 'counterspell', spell_slot_level: 3, metamagic: 'subtle',
  }))
})

it('keeps free decline when a saved reaction has lost its available slots', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...idle, known: false, reaction: { ...reaction, options: [], context: '法术位不足。可放弃。' } })
  gameApi.longCastingCommand.mockResolvedValue({ view: idle })
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '放弃本次反制' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'reaction',
    expect.objectContaining({ reaction_type: 'decline', spell_slot_level: null })))
})

it('starts the selected real break and shows saved progress', async () => {
  const onChanged = vi.fn()
  gameApi.longCastingCommand.mockResolvedValue({ view: progress })
  render(<LongCastingPanel {...props} onChanged={onChanged} />)
  fireEvent.click(await screen.findByText('修复术 · 修补物品'))
  fireEvent.click(screen.getByRole('radio'))
  fireEvent.click(screen.getByRole('button', { name: '开始修复术' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'start', {
    spell_name: '5e_2014:spell:mending', target,
  }))
  expect(await screen.findByRole('progressbar')).toHaveAttribute('value', '4')
  expect(onChanged).toHaveBeenCalledTimes(1)
})

it('restores a pending cast and lets its current operator continue or stop it', async () => {
  gameApi.longCastingView.mockResolvedValue(progress)
  gameApi.longCastingCommand.mockResolvedValue({ view: { ...progress, casting: { ...progress.casting, phase: 'interrupted', interruption_reason: 'cancelled' } } })
  render(<LongCastingPanel {...props} />)
  expect(await screen.findByRole('button', { name: '继续施法（6 秒）' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '停止施法' }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'cancel', { casting_id: 'cast-1' }))
  expect(await screen.findByText(/已经经过的时间和使用的资源保留/)).toBeVisible()
})

it('keeps the original retry available while blocking new actions', async () => {
  gameApi.pendingLongCasting.mockReturnValue('saved-command')
  gameApi.longCastingView.mockResolvedValue(progress)
  gameApi.recoverLongCasting.mockResolvedValue({ view: progress })
  render(<LongCastingPanel {...props} />)
  await screen.findByRole('progressbar')
  expect(screen.getByRole('button', { name: '继续施法（6 秒）' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '停止施法' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '取回施法结果' }))
  await waitFor(() => expect(gameApi.recoverLongCasting).toHaveBeenCalledWith('save', 'hero', 'user'))
})

it('waits for reactions before allowing the last repair effect', async () => {
  gameApi.longCastingView.mockResolvedValue({ ...progress, casting: { ...progress.casting,
    phase: 'ready', credited_rounds: 10, awaiting_reaction: true }, continue_disabled_reason: '等待反制选择。' })
  render(<LongCastingPanel {...props} />)
  expect(await screen.findByRole('button', { name: '确认修复结果' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '停止施法' })).toBeEnabled()
})

it('keeps the result visible after the last spell step and on reload', async () => {
  const completed = { ...idle, session_revision: 2, casting: { ...progress.casting,
    phase: 'completed', credited_rounds: 10, target_name: '折断的钥匙' } }
  gameApi.longCastingView.mockResolvedValue(progress)
  gameApi.longCastingCommand.mockResolvedValue({ view: completed })
  const panel = render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '继续施法（6 秒）' }))
  expect(await screen.findByText('已修复折断的钥匙的一处破损。')).toBeVisible()
  panel.unmount()
  gameApi.longCastingView.mockResolvedValue(completed)
  render(<LongCastingPanel {...props} />)
  expect(await screen.findByText('已修复折断的钥匙的一处破损。')).toBeVisible()
})

it('does not replace newer progress with a late command read', async () => {
  let resolve
  gameApi.longCastingView.mockResolvedValue(progress)
  gameApi.longCastingCommand.mockImplementation(() => new Promise(done => { resolve = done }))
  const panel = render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '继续施法（6 秒）' }))
  gameApi.longCastingView.mockResolvedValue({ ...progress, session_revision: 3,
    casting: { ...progress.casting, credited_rounds: 7 } })
  panel.rerender(<LongCastingPanel {...props} revision={3} />)
  await waitFor(() => expect(screen.getByRole('progressbar')).toHaveAttribute('value', '7'))
  await act(async () => resolve({ view: { ...progress, session_revision: 2, casting: { ...progress.casting, credited_rounds: 5 } } }))
  expect(screen.getByRole('progressbar')).toHaveAttribute('value', '7')
})

it('resumes a paid long-casting check without submitting another spell slot', async () => {
  const paidCheck = { type: 'bardic_counterspell_check', casting_id: 'peer-cast', pending_reaction_id: 'paid-check',
    target_id: 'counter-caster', expected_world_tick: 1, context: '反制检定已掷骰',
    check_roll: { d20: 9, rolls: [9], total: 12 },
    options: [{ type: 'bardic_counterspell_check', label: '使用诗人激励 d6', cost: '消耗一个 d6 激励骰' }],
  }
  gameApi.longCastingView.mockResolvedValue({ ...idle, known: false, reaction: paidCheck })
  gameApi.longCastingCommand.mockResolvedValue({ view: { ...idle, session_revision: 1 } })
  render(<LongCastingPanel {...props} />)
  expect(await screen.findByText('d20 9 · 检定总值 12')).toBeVisible()
  fireEvent.click(await screen.findByRole('button', { name: /使用诗人激励 d6/ }))
  await waitFor(() => expect(gameApi.longCastingCommand).toHaveBeenCalledWith('save', 'hero', 'user', 'reaction', {
    casting_id: 'peer-cast', pending_reaction_id: 'paid-check', target_id: 'counter-caster',
    expected_world_tick: 1, reaction_type: 'bardic_counterspell_check', spell_slot_level: null,
  }))
})

it('keeps the finished Cutting Words check visible to an observer who does not know Mending', async () => {
  const reaction = { type: 'cutting_words_counterspell_check', casting_id: 'peer-cast',
    pending_reaction_id: 'paid-check', target_id: 'counter-caster', expected_world_tick: 1,
    context: '等待所有参与者', check_roll: { d20: 11, rolls: [11], total: 14 },
    options: [{ type: 'cutting_words_counterspell_check', label: '使用切割之语 d6' }],
  }
  const observer = { ...idle, known: false }
  gameApi.longCastingView.mockResolvedValue({ ...observer, reaction })
  gameApi.longCastingCommand.mockResolvedValue({
    view: { ...observer, session_revision: 1 },
    result: { counterspell_check: { total: 12, dc: 14, success: false,
      cutting_words: [{ roll: 2 }], cutting_words_reduction: 2 } },
  })
  render(<LongCastingPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: /使用切割之语 d6/ }))
  expect(await screen.findByText('反制检定 14 − 切割之语 2 · 总值 12／DC 14 · 失败')).toBeVisible()
})
