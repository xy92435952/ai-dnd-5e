import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import ExplorationNarrativeCantripPanel from '../ExplorationNarrativeCantripPanel'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: {
  narrativeCantripView: vi.fn(), castNarrativeCantrip: vi.fn(),
  recoverNarrativeCantrip: vi.fn(), pendingNarrativeCantrip: vi.fn(),
} }))

const props = { sessionId: 'save', characterId: 'hero', userId: 'user', revision: 7 }
const initial = {
  session_revision: 7, world_tick: 3, board: { width: 12, height: 8, origin: { x: 2, y: 3, z: 5 } },
  spells: ['minor-illusion', 'prestidigitation', 'mage-hand'], active: [],
  cleanable_objects: [{ id: 'bell', name: '黄铜小铃' }],
}

beforeEach(() => {
  vi.resetAllMocks()
  gameApi.narrativeCantripView.mockResolvedValue(initial)
})

it('casts Dispel Magic at the selected spell level and creature', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    dispel_slots: [{ level: 3, remaining: 2 }, { level: 5, remaining: 1 }],
    dispel_targets: [{ id: 'hero', name: '自己' }, { id: 'guard', name: '值守卫兵' }],
  })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '持续法术（5环）：自动解除' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  const cast = screen.getByRole('button', { name: '施放消除魔法' })
  expect(cast).toBeDisabled()
  fireEvent.change(screen.getByLabelText('消除魔法环位'), { target: { value: '5' } })
  fireEvent.change(screen.getByLabelText('消除魔法目标'), { target: { value: 'guard' } })
  fireEvent.click(cast)
  expect(await screen.findByText('持续法术（5环）：自动解除')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'dispel-magic', spell_level: 5, target_id: 'guard', expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('ends the projected exploration concentration even when no cantrip can be cast', async () => {
  const reference = 'a'.repeat(64)
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [], board: null,
    disabled_reason: '此处没有可用的施法位置。',
    concentration: { spell_name: '塔莎狂笑术', reference, disabled_reason: null },
  })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '结束了专注。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  expect(screen.getByText('正在专注 · 塔莎狂笑术')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '结束专注' }))
  expect(await screen.findByText('结束了专注。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    operation: 'end-concentration', concentration_ref: reference,
    expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('casts Hideous Laughter only with a listed creature and selected resource', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    hideous_laughter_slots: [{ level: 2, resource: 'slot', remaining: 1 },
      { level: 1, resource: 'magic_initiate', remaining: 1 }],
    hideous_laughter_targets: [{ id: 'guard', name: '可见守卫' }],
  })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '目标通过了塔莎狂笑术的感知豁免。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  const cast = screen.getByRole('button', { name: '施放塔莎狂笑术' })
  expect(cast).toBeDisabled()
  fireEvent.change(screen.getByLabelText('塔莎狂笑术资源'), { target: { value: 'magic_initiate:1' } })
  fireEvent.change(screen.getByLabelText('塔莎狂笑术目标'), { target: { value: 'guard' } })
  fireEvent.click(cast)
  expect(await screen.findByText('目标通过了塔莎狂笑术的感知豁免。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'hideous-laughter', spell_level: 1, resource: 'magic_initiate', target_id: 'guard',
    expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('casts exploration Cure Wounds with the selected source, rank and touch target', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    cure_wounds_slots: [{ level: 1, resource: 'artificer_initiate', remaining: 1 },
      { level: 2, resource: 'artificer_initiate_slot', remaining: 1 }],
    cure_wounds_targets: [{ id: 'ally', name: '可触及同伴' }],
  })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '可触及同伴恢复 12 HP。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  const cast = screen.getByRole('button', { name: '施放治愈创伤' })
  expect(cast).toBeDisabled()
  expect(screen.getByLabelText('治愈创伤资源')).toHaveValue('artificer_initiate:1')
  fireEvent.change(screen.getByLabelText('治愈创伤资源'), { target: { value: 'artificer_initiate_slot:2' } })
  fireEvent.change(screen.getByLabelText('治愈创伤目标'), { target: { value: 'ally' } })
  fireEvent.click(cast)
  expect(await screen.findByText('可触及同伴恢复 12 HP。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'cure-wounds', spell_level: 2, target_id: 'ally', resource: 'artificer_initiate_slot',
    expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('requires two distinct touch targets for the chosen exploration Twinned rank', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    cure_wounds_slots: [{ level: 1, resource: 'artificer_initiate', remaining: 1 },
      { level: 2, resource: 'artificer_initiate_slot', remaining: 1 }],
    cure_wounds_targets: [{ id: 'ally', name: '触及同伴' }, { id: 'guard', name: '可见卫兵' }],
    cure_wounds_distant_targets: [{ id: 'far', name: '30 尺同伴' }],
    cure_wounds_twinned_levels: [1],
  })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '两个原目标已治疗。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  const cast = screen.getByRole('button', { name: '施放治愈创伤' })
  const resource = screen.getByLabelText('治愈创伤资源')
  const meta = screen.getByLabelText('治愈创伤超魔')
  fireEvent.change(meta, { target: { value: 'twinned' } })
  const second = screen.getByLabelText('第二个治疗目标')
  expect(second).toBeDisabled()
  fireEvent.change(screen.getByLabelText('治愈创伤目标'), { target: { value: 'ally' } })
  expect(within(second).queryByRole('option', { name: '触及同伴' })).not.toBeInTheDocument()
  expect(within(second).queryByRole('option', { name: '30 尺同伴' })).not.toBeInTheDocument()
  expect(cast).toBeDisabled()
  fireEvent.change(second, { target: { value: 'guard' } })
  expect(cast).toBeEnabled()
  fireEvent.change(resource, { target: { value: 'artificer_initiate_slot:2' } })
  expect(within(meta).getByRole('option', { name: '孪生 · 2 点 · 两个触及目标' })).toBeDisabled()
  expect(cast).toBeDisabled()
  fireEvent.change(resource, { target: { value: 'artificer_initiate:1' } })
  fireEvent.click(cast)
  expect(await screen.findByText('两个原目标已治疗。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'cure-wounds', spell_level: 1, target_id: 'ally', second_target_id: 'guard',
    resource: 'artificer_initiate', metamagic: 'twinned', expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('switches to authoritative Distant Cure Wounds targets and sends the chosen metamagic', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    cure_wounds_slots: [{ level: 1, resource: 'artificer_initiate', remaining: 1 }],
    cure_wounds_targets: [{ id: 'hero', name: '自己' }],
    cure_wounds_distant_targets: [{ id: 'hero', name: '自己' }, { id: 'ally', name: '30 尺同伴' }],
  })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '同伴恢复 7 HP。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  expect(screen.queryByRole('option', { name: '30 尺同伴' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('治愈创伤超魔'), { target: { value: 'distant' } })
  fireEvent.change(screen.getByLabelText('治愈创伤目标'), { target: { value: 'ally' } })
  fireEvent.click(screen.getByRole('button', { name: '施放治愈创伤' }))
  expect(await screen.findByText('同伴恢复 7 HP。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'cure-wounds', spell_level: 1, target_id: 'ally', resource: 'artificer_initiate', metamagic: 'distant',
    expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('sends a sorted sound schedule without a continuous presentation', async () => {
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '次级幻象生效。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  fireEvent.change(screen.getByLabelText('幻象表现'), { target: { value: 'scheduled' } })
  fireEvent.change(screen.getByLabelText('第 1 段时点'), { target: { value: '2' } })
  fireEvent.change(screen.getByLabelText('第 1 段声响描述'), { target: { value: ' 厚门回响 ' } })
  fireEvent.change(screen.getByLabelText('第 1 段音量'), { target: { value: 'scream' } })
  fireEvent.click(screen.getByRole('button', { name: '添加一段声响' }))
  const cast = screen.getByRole('button', { name: '施放戏法' })
  expect(cast).toBeDisabled()
  fireEvent.change(screen.getByLabelText('第 2 段声响描述'), { target: { value: '一串脚步声' } })
  fireEvent.click(cast)
  expect(await screen.findByText('次级幻象生效。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'minor-illusion', sound_schedule: [
      { offset_rounds: 0, description: '一串脚步声' }, { offset_rounds: 2, description: '厚门回响', sound_volume: 'scream' },
    ],
    point: { x: 2, y: 3, z: 5 }, expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('sends image and sound in one cast when enabled by the actor view', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, improved_minor_illusion: true })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '次级幻象生效。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  fireEvent.change(screen.getByLabelText('幻象形式'), { target: { value: 'combined' } })
  const cast = screen.getByRole('button', { name: '施放戏法' })
  expect(cast).toBeDisabled()
  fireEvent.change(screen.getByLabelText('伴随声响描述'), { target: { value: ' 门板颤响 ' } })
  fireEvent.change(screen.getByLabelText('音量'), { target: { value: 'whisper' } })
  fireEvent.click(cast)
  expect(await screen.findByText('次级幻象生效。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'minor-illusion', illusion_mode: 'image', intent: '',
    accompanying_sound: { description: '门板颤响', sound_volume: 'whisper' },
    point: { x: 2, y: 3, z: 5 }, expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('sends a custom object description instead of AI intent', async () => {
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '次级幻象生效。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  fireEvent.change(screen.getByLabelText('幻象形式'), { target: { value: 'image' } })
  fireEvent.change(screen.getByLabelText('幻象表现'), { target: { value: 'custom' } })
  const cast = screen.getByRole('button', { name: '施放戏法' })
  expect(cast).toBeDisabled()
  fireEvent.change(screen.getByLabelText('五尺立方内的物体描述'), { target: { value: ' 覆着松针的小石碑 ' } })
  fireEvent.click(cast)
  expect(await screen.findByText('次级幻象生效。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'minor-illusion', illusion_mode: 'image', illusion_description: '覆着松针的小石碑',
    point: { x: 2, y: 3, z: 5 }, expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('uses an owned slot and sends a bounded appearance choice without a target actor', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    disguise_slots: [{ level: 2, resource: 'slot', remaining: 1 }] })
  gameApi.castNarrativeCantrip.mockResolvedValue({ narration: '易容术生效。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  fireEvent.change(screen.getByLabelText('高度变化（英寸）'), { target: { value: '-13' } })
  const cast = screen.getByRole('button', { name: '施放易容术' })
  expect(cast).toBeDisabled()
  fireEvent.change(screen.getByLabelText('高度变化（英寸）'), { target: { value: '-12' } })
  fireEvent.change(screen.getByLabelText('体态'), { target: { value: 'slimmer' } })
  fireEvent.change(screen.getByLabelText('装束'), { target: { value: 'ai' } })
  fireEvent.change(screen.getByLabelText('装束意图（可选）'), { target: { value: '普通旅人' } })
  fireEvent.click(cast)
  expect(await screen.findByText('易容术生效。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save','hero','user',{
    spell:'disguise-self', spell_level:2, resource:'slot', intent:'普通旅人',
    appearance:{ height_inches:-12, build:'slimmer', outfit:null }, expected_session_revision:7, expected_world_tick:3,
  })
})

it('sends only the selected authorized disguise metamagic', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    disguise_slots: [{ level: 1, resource: 'slot', remaining: 1 }],
    disguise_metamagic_options: ['extended'] })
  gameApi.castNarrativeCantrip.mockResolvedValue({ narration: '易容术生效，持续两小时。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  const metamagic = screen.getByRole('combobox', { name: '易容术超魔' })
  expect(screen.queryByRole('option', { name: /精妙法术/ })).toBeNull()
  fireEvent.change(metamagic, { target: { value: 'extended' } })
  fireEvent.click(screen.getByRole('button', { name: '施放易容术' }))
  expect(await screen.findByText('易容术生效，持续两小时。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user',
    expect.objectContaining({ spell: 'disguise-self', metamagic: 'extended', spell_level: 1 }))
})

it('submits the explicit custom disguise description and skips AI outfit selection', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [],
    disguise_slots: [{ level: 1, resource: 'slot', remaining: 1 }] })
  gameApi.castNarrativeCantrip.mockResolvedValue({ narration: '易容术生效。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  fireEvent.change(screen.getByLabelText('装束'), { target: { value: 'custom' } })
  const cast = screen.getByRole('button', { name: '施放易容术' })
  expect(cast).toBeDisabled()
  fireEvent.change(screen.getByLabelText('外观描述'), { target: { value: '  铜扣短衣和黑漆刀鞘  ' } })
  fireEvent.click(cast)
  expect(await screen.findByText('易容术生效。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'disguise-self', spell_level: 1, resource: 'slot', intent: '',
    appearance: { height_inches: 0, build: 'same', outfit: 'custom', appearance_description: '铜扣短衣和黑漆刀鞘' },
    expected_session_revision: 7, expected_world_tick: 3,
  })
})

it('selects a visible character for examination without treating an unavailable touch as an action', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [], visible_appearances: [
    { subject_id:'visitor', name:'来客', description:'一套朴素的便装', can_touch:false },
  ] })
  gameApi.castNarrativeCantrip.mockResolvedValue({ narration:'你仔细查看，一时没发现异常。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  expect(screen.getByRole('button',{name:'接触检查'})).toBeDisabled()
  fireEvent.click(screen.getByRole('button',{name:'仔细查看外观'}))
  expect(await screen.findByRole('status')).toHaveTextContent('一时没发现异常')
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save','hero','user',{
    subject_id:'visitor', operation:'examine', expected_session_revision:7, expected_world_tick:3,
  })
})

it('charges a combat action for physical examination and binds the actor-scoped battle', async () => {
  const battle = { combat_id:'battle',expected_turn_token:'1:0:hero',expected_combat_revision:2,
    action_available:true,touch_cost:'action' }
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial,spells:[],battle,visible_appearances:[
    { subject_id:'visitor',name:'来客',description:'一套朴素的便装',can_touch:true },
  ] })
  gameApi.castNarrativeCantrip.mockResolvedValue({ narration:'你识破了易容。' })
  render(<ExplorationNarrativeCantripPanel {...props} combatMode combatRevision={2} />)
  fireEvent.click(await screen.findByText('战场物件 · 你的视角'))
  fireEvent.click(screen.getByRole('button',{name:'接触检查（动作）'}))
  expect(await screen.findByRole('status')).toHaveTextContent('识破了易容')
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save','hero','user',{
    subject_id:'visitor',operation:'touch',expected_session_revision:7,expected_world_tick:3,
    battle:{ combat_id:'battle',expected_turn_token:'1:0:hero',expected_combat_revision:2 },
  })
})

it('uses a newer actor view revision after room presence changes', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, session_revision:8, spells:[],
    disguise_slots:[{ level:1, resource:'slot', remaining:1 }] })
  gameApi.castNarrativeCantrip.mockResolvedValue({ narration:'易容术生效。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索施法与外观'))
  const button = screen.getByRole('button',{name:'施放易容术'})
  expect(button).toBeEnabled()
  fireEvent.click(button)
  expect(await screen.findByText('易容术生效。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledWith('save','hero','user',
    expect.objectContaining({ expected_session_revision:8, expected_world_tick:3 }))
})

it.each([
  ['minor-illusion', '一声铃响', { point: { x: 4, y: 3, z: 5 } }],
  ['prestidigitation', '污渍褪去', { object_id: 'bell' }],
  ['mage-hand', '手掌摊开', { point: { x: 4, y: 3, z: 5 } }],
])('submits the authorized target and selected effect for %s', async (spell, intent, target) => {
  const onChanged = vi.fn()
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '戏法生效。' })
  render(<ExplorationNarrativeCantripPanel {...props} onChanged={onChanged} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  fireEvent.change(screen.getByLabelText('探索戏法'), { target: { value: spell } })
  const submit = screen.getByRole('button', { name: '施放戏法' })
  if (spell === 'prestidigitation') {
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByLabelText('清洁物件'), { target: { value: 'bell' } })
  } else {
    fireEvent.change(screen.getByLabelText('横向格'), { target: { value: '4' } })
  }
  fireEvent.change(screen.getByLabelText('表现意图（可选）'), { target: { value: ' ' + intent + ' ' } })
  fireEvent.click(submit)
  expect(await screen.findByText('戏法生效。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell, intent, expected_session_revision: 7, expected_world_tick: 3, ...target,
  })
  expect(onChanged).toHaveBeenCalledOnce()
})

it('refreshes by reading and uses explicit original receipt recovery', async () => {
  gameApi.pendingNarrativeCantrip.mockReturnValue(true)
  gameApi.recoverNarrativeCantrip.mockResolvedValue({ status: 'countered', narration: '法师之手被反制。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  const recover = await screen.findByRole('button', { name: '取回原施法结果' })
  await waitFor(() => expect(gameApi.narrativeCantripView).toHaveBeenCalledWith('save', 'hero'))
  expect(gameApi.recoverNarrativeCantrip).not.toHaveBeenCalled()
  expect(gameApi.castNarrativeCantrip).not.toHaveBeenCalled()
  fireEvent.click(recover)
  expect(await screen.findByText('法师之手被反制。')).toBeVisible()
  expect(gameApi.recoverNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user')
})

it('blocks stale scene coordinates', async () => {
  render(<ExplorationNarrativeCantripPanel {...props} revision={8} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  expect(screen.getByRole('button', { name: '施放戏法' })).toBeDisabled()
})

it('submits the image mode without changing other cantrip requests', async () => {
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '出现一个木箱的幻象。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  fireEvent.change(screen.getByLabelText('幻象形式'), { target: { value: 'image' } })
  expect(screen.getByPlaceholderText('例如一个木箱')).toBeVisible()
  fireEvent.change(screen.getByLabelText('表现意图（可选）'), { target: { value: '一个木箱' } })
  fireEvent.click(screen.getByRole('button', { name: '施放戏法' }))
  expect(await screen.findByText('出现一个木箱的幻象。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    spell: 'minor-illusion', illusion_mode: 'image', intent: '一个木箱',
    expected_session_revision: 7, expected_world_tick: 3, point: { x: 2, y: 3, z: 5 },
  })
})

it('shows a private observation to a character without spells and recovers interaction by the same command path', async () => {
  const box = { id: 'image-id', object_name: '木箱', point: { x: 4, y: 3, z: 0 }, faint: false, can_touch: true }
  const view = { ...initial, spells: [], observed_images: [box] }
  gameApi.narrativeCantripView.mockResolvedValueOnce(view).mockResolvedValue({
    ...view, observed_images: [{ ...box, faint: true }],
  })
  gameApi.castNarrativeCantrip.mockResolvedValue({ status: 'resolved', narration: '你识破了这道图像。' })
  render(<ExplorationNarrativeCantripPanel {...props} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  expect(screen.queryByRole('button', { name: '施放戏法' })).not.toBeInTheDocument()
  expect(screen.getByText('木箱，位置 (4, 3)')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '触摸' }))
  expect(await screen.findByText(/微弱的幻象/)).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    operation: 'touch', illusion_id: 'image-id', expected_session_revision: 7, expected_world_tick: 3,
  })
  expect(screen.queryByRole('button', { name: '触摸' })).not.toBeInTheDocument()
})

it('synchronizes the session after a stale illusion interaction without replaying it', async () => {
  const image = { id: 'old-image', object_name: '木箱', point: { x: 2, y: 3, z: 0 }, faint: false, can_touch: true }
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, observed_images: [image] })
  gameApi.castNarrativeCantrip.mockRejectedValue(Object.assign(new Error('场景已更新'), { status: 409 }))
  const refreshSession = vi.fn()
  render(<ExplorationNarrativeCantripPanel {...props} onChanged={refreshSession} />)
  fireEvent.click(await screen.findByText('探索戏法 · AI 主持'))
  fireEvent.click(screen.getByRole('button', { name: '仔细查看' }))
  expect(await screen.findByText('场景已更新')).toBeVisible()
  expect(refreshSession).toHaveBeenCalledOnce()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledOnce()
})

it('shows only the controlled character’s view in combat', async () => {
  gameApi.narrativeCantripView.mockResolvedValue({ spells: [], observed_images: [
    { id: 'battle-image', object_name: '木箱', point: { x: 4, y: 3, z: 0 }, faint: true, can_touch: true },
  ] })
  render(<ExplorationNarrativeCantripPanel {...props} combatMode />)
  fireEvent.click(await screen.findByText('战场物件 · 你的视角'))
  expect(await screen.findByText(/微弱的幻象/)).toBeVisible()
  expect(screen.queryByRole('button', { name: '仔细查看' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '施放戏法' })).not.toBeInTheDocument()
})

it('binds battle and turn, requires an explicit action for a second touch and disables stale choices', async () => {
  const battle = { combat_id: 'battle', expected_turn_token: '2:0:hero', expected_combat_revision: 5,
    action_available: true, touch_cost: 'action' }
  const image = { id: 'battle-image', object_name: '木箱', point: { x: 4, y: 3, z: 0 }, faint: false, can_touch: true }
  gameApi.narrativeCantripView.mockResolvedValue({ ...initial, spells: [], battle, observed_images: [image] })
  gameApi.castNarrativeCantrip.mockResolvedValue({ narration: '你识破了这道图像。' })
  const { rerender } = render(<ExplorationNarrativeCantripPanel {...props} combatMode combatRevision={6} />)
  fireEvent.click(await screen.findByText('战场物件 · 你的视角'))
  expect(screen.getByRole('button', { name: '触摸（动作）' })).toBeDisabled()
  rerender(<ExplorationNarrativeCantripPanel {...props} combatMode combatRevision={5} />)
  fireEvent.click(screen.getByRole('button', { name: '触摸（动作）' }))
  expect(await screen.findByText('你识破了这道图像。')).toBeVisible()
  expect(gameApi.castNarrativeCantrip).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', {
    operation: 'touch', illusion_id: image.id, allow_action: true, expected_session_revision: 7, expected_world_tick: 3,
    battle: { combat_id: 'battle', expected_turn_token: '2:0:hero', expected_combat_revision: 5 },
  })
})
