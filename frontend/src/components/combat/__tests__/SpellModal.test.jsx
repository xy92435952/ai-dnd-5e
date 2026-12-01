import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { gameApi } from '../../../api/client'
import SpellModal from '../SpellModal'

describe('SpellModal', () => {
  afterEach(() => vi.restoreAllMocks())
  it.each(['formal', 'custom', 'accessories'])('sends the %s Disguise Self appearance to Cast and Ready', async variant => {
    const outfit = variant === 'accessories' ? 'ordinary' : variant
    const spell = { name:'易容术', name_en:'Disguise Self', level:1, type:'utility', target_type:'self' }
    const p = { id:'p', hp_current:12, feats:[{name:'Magic Initiate',spell:'Disguise Self'}],
      class_resources:{ magic_initiate_spell_uses_remaining:1 } }
    vi.spyOn(gameApi, 'narrativeCantripView').mockResolvedValue({ combat_disguise_slots: [
      { level: 1, resource: 'magic_initiate', remaining: 1 }, { level: 1, resource: 'slot', remaining: 1 },
    ] })
    const cast = vi.fn(), ready = vi.fn()
    render(<SpellModal sessionId="session" spells={[spell]} quickPick={spell.name} slots={{ '1st':1 }} playerId="p"
      selectedTarget="foe" combat={{ entities:{ p, foe:{ id:'foe', hp_current:12, is_enemy:true } } }}
      onCast={cast} onReady={ready} />)
    fireEvent.change(await screen.findByLabelText('易容术资源'),{target:{value:'slot'}})
    fireEvent.change(screen.getByLabelText('高度变化（英寸）'),{target:{value:'12'}})
    fireEvent.change(screen.getByLabelText('体态'),{target:{value:'broader'}})
    fireEvent.change(screen.getByLabelText('装束'),{target:{value:outfit}})
    const button = screen.getByRole('button',{name:'施放【易容术】'})
    const readyButton = screen.getByRole('button',{name:'准备【易容术】'})
    const appearance = { height_inches:12, build:'broader', outfit }
    if (outfit === 'custom') {
      expect(button).toBeDisabled()
      expect(readyButton).toBeDisabled()
      appearance.appearance_description = '面上淡色雀斑，披蓝布护肩'
      fireEvent.change(screen.getByLabelText('外观描述'), { target:{ value: ` ${appearance.appearance_description} ` } })
    }
    if (variant === 'accessories') {
      fireEvent.click(screen.getByText('新增幻象配饰'))
      fireEvent.click(screen.getByRole('button', { name: '添加配饰' }))
      expect(button).toBeDisabled()
      expect(readyButton).toBeDisabled()
      appearance.illusory_accessories = ['一顶银边宽檐帽']
      fireEvent.change(screen.getByLabelText('配饰 1 的外观'), { target: { value: '  一顶银边宽檐帽  ' } })
    }
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(cast).toHaveBeenCalledExactlyOnceWith(spell,1,{
      disguise_cast:{ appearance, resource:'slot' },
    })
    fireEvent.click(readyButton)
    expect(ready).toHaveBeenCalledExactlyOnceWith(spell,1,'foe',{
      disguise_cast:{ appearance, resource:'slot' },
    })
  })

  it('offers only the server-authorized Magic Initiate use when a spellbook spell is unprepared', async () => {
    const spell = { name: '易容术', name_en: 'Disguise Self', level: 1, type: 'utility', target_type: 'self' }
    vi.spyOn(gameApi, 'narrativeCantripView').mockResolvedValue({
      combat_disguise_slots: [{ level: 1, resource: 'magic_initiate', remaining: 1 }],
    })
    const p = { id: 'p', hp_current: 12, char_class: 'Wizard', known_spells: [spell.name], prepared_spells: [] }
    const cast = vi.fn(), ready = vi.fn()
    render(<SpellModal sessionId="session" spells={[spell]} quickPick={spell.name} slots={{ '1st': 2 }}
      playerId="p" selectedTarget="foe" combat={{ entities: { p, foe: { id: 'foe', is_enemy: true } } }}
      onCast={cast} onReady={ready} />)
    const resources = await screen.findByLabelText('易容术资源')
    expect(within(resources).getAllByRole('option').map(option => option.value)).toEqual(['magic_initiate'])
    expect(screen.getByRole('button', { name: '施放【易容术】' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: '施放【易容术】' }))
    fireEvent.click(screen.getByRole('button', { name: '准备【易容术】' }))
    expect(cast).toHaveBeenCalledWith(spell, 1, { disguise_cast: expect.objectContaining({ resource: 'magic_initiate' }) })
    expect(ready).toHaveBeenCalledWith(spell, 1, 'foe', { disguise_cast: expect.objectContaining({ resource: 'magic_initiate' }) })
  })

  it('preserves the selected Artificer Initiate payment and preparation source', async () => {
    const spell = { name: '易容术', name_en: 'Disguise Self', level: 1, type: 'utility', target_type: 'self' }
    vi.spyOn(gameApi, 'narrativeCantripView').mockResolvedValue({ combat_disguise_slots: [
      { level: 1, resource: 'artificer_initiate', remaining: 1 },
      { level: 1, resource: 'artificer_initiate_slot', remaining: 1 },
    ] })
    const cast = vi.fn(), ready = vi.fn()
    const p = { id: 'p', hp_current: 12 }
    render(<SpellModal sessionId="session" spells={[spell]} quickPick={spell.name} slots={{ '1st': 1 }}
      playerId="p" selectedTarget="foe" combat={{ entities: { p, foe: { id: 'foe', is_enemy: true } } }}
      onCast={cast} onReady={ready} />)
    const select = await screen.findByLabelText('易容术资源')
    fireEvent.change(select, { target: { value: 'artificer_initiate_slot' } })
    fireEvent.click(screen.getByRole('button', { name: '施放【易容术】' }))
    fireEvent.change(select, { target: { value: 'artificer_initiate' } })
    fireEvent.click(screen.getByRole('button', { name: '准备【易容术】' }))
    expect(cast).toHaveBeenCalledWith(spell, 1, {
      disguise_cast: expect.objectContaining({ resource: 'artificer_initiate_slot' }),
    })
    expect(ready).toHaveBeenCalledWith(spell, 1, 'foe', {
      disguise_cast: expect.objectContaining({ resource: 'artificer_initiate' }),
    })
  })

  it('requires a new choice when the explicitly selected slot disappears on the next revision', async () => {
    const spell = { name: '易容术', name_en: 'Disguise Self', level: 1, type: 'utility', target_type: 'self' }
    let completeRefresh
    const feat = { level: 1, resource: 'magic_initiate', remaining: 1 }
    vi.spyOn(gameApi, 'narrativeCantripView')
      .mockResolvedValueOnce({ combat_disguise_slots: [feat, { level: 1, resource: 'slot', remaining: 1 }] })
      .mockImplementationOnce(() => new Promise(resolve => { completeRefresh = resolve }))
    const entities = { p: { id: 'p', hp_current: 12 }, foe: { id: 'foe', hp_current: 12, is_enemy: true } }
    const cast = vi.fn(), ready = vi.fn()
    const modal = combatRevision => <SpellModal sessionId="session" spells={[spell]} quickPick={spell.name}
      slots={{ '1st': 1 }} playerId="p" selectedTarget="foe" combat={{ entities, combat_revision: combatRevision }}
      onCast={cast} onReady={ready} />
    const { rerender } = render(modal(1))
    fireEvent.change(await screen.findByLabelText('易容术资源'), { target: { value: 'slot' } })
    const button = screen.getByRole('button', { name: '施放【易容术】' })
    const readyButton = screen.getByRole('button', { name: '准备【易容术】' })
    expect(button).toBeEnabled()
    rerender(modal(2))
    expect(button).toBeDisabled()
    expect(readyButton).toBeDisabled()
    await act(async () => completeRefresh({ combat_disguise_slots: [feat] }))
    const selector = await screen.findByLabelText('易容术资源')
    expect(selector).toHaveValue('')
    expect(button).toBeDisabled()
    expect(readyButton).toBeDisabled()
    fireEvent.click(button)
    expect(cast).not.toHaveBeenCalled()
    fireEvent.change(selector, { target: { value: feat.resource } })
    expect(button).toBeEnabled()
    expect(readyButton).toBeEnabled()
  })

  it('keeps actions disabled on a failed view read and offers a retry', async () => {
    const spell = { name: '易容术', name_en: 'Disguise Self', level: 1, type: 'utility', target_type: 'self' }
    vi.spyOn(gameApi, 'narrativeCantripView').mockRejectedValueOnce(new Error('unavailable'))
      .mockResolvedValue({ combat_disguise_slots: [{ level: 1, resource: 'mask_of_many_faces', remaining: null }] })
    const ready = vi.fn()
    render(<SpellModal sessionId="session" spells={[spell]} quickPick={spell.name}
      playerId="p" selectedTarget="foe" combat={{ entities: { p: { id: 'p' }, foe: { id: 'foe', is_enemy: true } } }}
      onCast={vi.fn()} onReady={ready} />)
    const retry = await screen.findByRole('button', { name: '重试读取易容术资源' })
    const readyButton = screen.getByRole('button', { name: '准备【易容术】' })
    expect(readyButton).toBeDisabled()
    fireEvent.click(retry)
    expect(await screen.findByLabelText('易容术资源')).toHaveValue('mask_of_many_faces')
    expect(screen.getByText(/由万面大师随意施放/)).toBeInTheDocument()
    fireEvent.click(readyButton)
    expect(ready).toHaveBeenCalledWith(spell, 1, 'foe',
      { disguise_cast: expect.objectContaining({ resource: 'mask_of_many_faces' }) })
  })

  it('chooses a single Minor Illusion mode and an exact elevated placement', async () => {
    const spell = { name: '次级幻象', name_en: 'Minor Illusion', level: 0, range: 6, type: 'utility', casting_time: 'action' }
    const cast = vi.fn(), ready = vi.fn()
    render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p"
      combat={{ entities: { p: { id: 'p', char_class: 'Wizard' }, enemy: { id: 'enemy' } },
        entity_positions: { p: { x: 5, y: 5, z: 0 } } }}
      selectedTarget="enemy" onCast={cast} onReady={ready} />)
    const mode = await screen.findByRole('combobox', { name: '幻象形式' })
    expect(within(mode).queryByRole('option', { name: '物体图像与声响' })).not.toBeInTheDocument()
    fireEvent.change(mode, { target: { value: 'sound' } })
    const presentation = screen.getByRole('combobox', { name: '幻象表现' })
    expect(within(presentation).queryByRole('option', { name: '木箱' })).not.toBeInTheDocument()
    fireEvent.change(presentation, { target: { value: 'footsteps' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: '横格' }), { target: { value: '12' } })
    const button = screen.getByRole('button', { name: '施放【次级幻象】' })
    expect(button).toBeDisabled()
    fireEvent.change(screen.getByRole('spinbutton', { name: '横格' }), { target: { value: '11' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: '高度（尺）' }), { target: { value: '5.5' } })
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(cast).toHaveBeenCalledExactlyOnceWith(spell, 0, {
      illusion_placement: { mode: 'sound', option_id: 'footsteps', point: { x: 11, y: 5, z: 5.5 } },
    })
    fireEvent.change(screen.getByRole('spinbutton', { name: '横格' }), { target: { value: '12' } })
    const readyButton = screen.getByRole('button', { name: '准备【次级幻象】' })
    fireEvent.change(presentation, { target: { value: 'custom' } })
    expect(readyButton).toBeDisabled()
    fireEvent.change(screen.getByRole('textbox', { name: '声响描述' }), { target: { value: '  钥匙碰撞声 ' } })
    fireEvent.change(screen.getByLabelText('音量'), { target: { value: 'whisper' } })
    fireEvent.click(readyButton)
    expect(ready).toHaveBeenCalledExactlyOnceWith(spell,0,'enemy',{
      illusion_placement: { mode:'sound', option_id:'custom', illusion_description:'钥匙碰撞声', sound_volume:'whisper', point:{x:12,y:5,z:5.5} },
    })
    ready.mockClear()
    fireEvent.change(presentation, { target: { value: 'scheduled' } })
    expect(readyButton).toBeDisabled()
    fireEvent.change(screen.getByLabelText('第 1 段时点'), { target: { value: '9' } })
    fireEvent.change(screen.getByLabelText('第 1 段声响描述'), { target: { value: '最后一次铃响' } })
    fireEvent.change(screen.getByLabelText('第 1 段音量'), { target: { value: 'scream' } })
    fireEvent.click(readyButton)
    expect(ready).toHaveBeenCalledExactlyOnceWith(spell,0,'enemy',{
      illusion_placement: { mode:'sound', option_id:'scheduled', point:{x:12,y:5,z:5.5},
        sound_schedule:[{offset_rounds:9,description:'最后一次铃响',sound_volume:'scream'}] },
    })
  })

  it('holds one image of an Illusion wizard with its own sound schedule', async () => {
    const spell = { name: '次级幻象', name_en: 'Minor Illusion', level: 0, range: 6, type: 'utility', casting_time: 'action' }
    const cast = vi.fn(), ready = vi.fn()
    render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p"
      combat={{ entities: { p: { id: 'p', improved_minor_illusion: true }, foe: { id: 'foe' } },
        entity_positions: { p: { x: 5, y: 5, z: 0 } } }}
      selectedTarget="foe" onCast={cast} onReady={ready} />)
    fireEvent.change(await screen.findByLabelText('幻象形式'), { target: { value: 'combined' } })
    const readyButton = screen.getByRole('button', { name: '准备【次级幻象】' })
    const castButton = screen.getByRole('button', { name: '施放【次级幻象】' })
    expect(readyButton).toBeDisabled()
    expect(castButton).toBeDisabled()
    fireEvent.change(screen.getByLabelText('伴随声响表现'), { target: { value: 'scheduled' } })
    fireEvent.change(screen.getByLabelText('第 1 段时点'), { target: { value: '2' } })
    fireEvent.change(screen.getByLabelText('第 1 段声响描述'), { target: { value: '木腿擦地声' } })
    const plan = { illusion_placement: {
      mode: 'image', option_id: 'chest', point: { x: 5, y: 5, z: 0 },
      accompanying_sound: { sound_schedule: [{ offset_rounds: 2, description: '木腿擦地声' }] },
    } }
    fireEvent.click(readyButton)
    fireEvent.click(castButton)
    expect(ready).toHaveBeenCalledExactlyOnceWith(spell, 0, 'foe', plan)
    expect(cast).toHaveBeenCalledExactlyOnceWith(spell, 0, plan)
  })

  it.each([
    ['护盾', 'Shield', 1, 'reaction', { combat_mode: 'reaction' }],
    ['反制法术', 'Counterspell', 3, 'reaction', { combat_mode: 'reaction' }],
    ['旧护盾', 'Shield', 1, '反应', undefined],
  ])('keeps %s readable and only castable from a reaction window', async (name, nameEn, level, castingTime, support) => {
    const spell = { name, name_en: nameEn, level, casting_time: castingTime, type: 'utility', support,
      desc: '满足触发时通过反应施放。' }
    const onCast = vi.fn()
    const onReady = vi.fn()
    render(<SpellModal spells={[spell]} quickPick={name} slots={{ '1st': 2, '3rd': 1 }}
      playerId="hero" combat={{ entities: { hero: { id: 'hero', char_class: 'Wizard' } } }}
      onCast={onCast} onReady={onReady} />)

    const cast = await screen.findByRole('button', { name: `施放【${name}】` })
    expect(screen.getByText(spell.desc)).toBeInTheDocument()
    expect(cast).toHaveAttribute('title', '反应法术只能在触发时施放，请在反应窗口选择。')
    expect(cast).toBeDisabled()
    const ready = screen.getByRole('button', { name: `准备【${name}】` })
    expect(ready).toBeDisabled()
    fireEvent.click(cast)
    fireEvent.click(ready)
    expect(onCast).not.toHaveBeenCalled()
    expect(onReady).not.toHaveBeenCalled()
  })

  it('disables casting and Ready for server armor restrictions and recovers on a fresh snapshot', async () => {
    const spell = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage', casting_time: 'action' }
    const hero = { id: 'p', char_class: 'Wizard', spell_casting_block_reason: '没有重甲熟练，不能施法；请先卸下这件装备。' }
    const props = { spells: [spell], slots: { '1st': 2 }, quickPick: spell.name, playerId: 'p', selectedTarget: 'e',
      combat: { entities: { p: hero, e: { id: 'e', name: '敌人', is_enemy: true, hp_current: 20 } } },
      onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} />)
    await waitFor(() => expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled())
    expect(screen.getByRole('button', { name: '准备【魔法飞弹】' })).toBeDisabled()
    expect(screen.getAllByText(/没有重甲熟练/).length).toBeGreaterThan(0)
    expect(props.onCast).not.toHaveBeenCalled()
    rerender(<SpellModal {...props} combat={{ entities: { ...props.combat.entities,
      p: { ...hero, spell_casting_block_reason: null } } }} />)
    await waitFor(() => expect(screen.getByRole('button', { name: /施放/ })).toBeEnabled())
    expect(screen.getByRole('button', { name: '准备【魔法飞弹】' })).toBeEnabled()
  })
  it('only offers learned executable metamagic and blocks a stale selection', async () => {
    const spell={name:'魔法飞弹',name_en:'Magic Missile',level:1,type:'damage',casting_time:'action',
      component_definition: { spell_id: '5e_2014:spell:magic-missile', components: ['V', 'S'] }}
    const actor={id:'p',char_class:'Sorcerer',level:3,class_resources:{sorcery_points:3,metamagic_known:['quickened','subtle']},
      spell_material_status: { '5e_2014:spell:magic-missile': null }}
    const props={spells:[spell],slots:{'1st':2},quickPick:spell.name,playerId:'p',selectedTarget:'e',
      combat:{entities:{p:actor,e:{id:'e',is_enemy:true,hp_current:20}}},onCast:vi.fn(),onClose:vi.fn()}
    const {rerender}=render(<SpellModal {...props} />)
    const choice=await screen.findByRole('combobox',{name:'超魔选择'})
    expect(within(choice).queryByRole('option',{name:/延时/})).not.toBeInTheDocument()
    expect(within(choice).getByRole('option',{name:/精妙 · 1 点/})).toBeEnabled()
    fireEvent.change(choice,{target:{value:'quickened'}})
    rerender(<SpellModal {...props} combat={{entities:{...props.combat.entities,p:{...actor,
      class_resources:{sorcery_points:3,metamagic_known:['distant','subtle']}}}}} />)
    expect(screen.getByRole('button',{name:/施放/})).toBeDisabled()
    expect(props.onCast).not.toHaveBeenCalled()
  })
  it('uses the server Subtle preview after a somatic block for casting and Ready', async () => {
    const id = '5e_2014:spell:magic-missile'
    const spell = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage', casting_time: 'action',
      component_definition: { spell_id: id, components: ['V', 'S'] } }
    const caster = { id: 'p', char_class: 'Sorcerer', level: 3,
      class_resources: { sorcery_points: 1, metamagic_known: ['subtle', 'quickened'] },
      spell_material_status: { [id]: '姿势成分需要一只空手' }, spell_subtle_material_status: { [id]: null } }
    const cast = vi.fn()
    const props = { spells: [spell], quickPick: spell.name, playerId: 'p', selectedTarget: 'e', slots: { '1st': 1 },
      combat: { entities: { p: caster, e: { id: 'e', is_enemy: true, hp_current: 20 } } },
      onCast: cast, onReady: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} />)
    const choice = await screen.findByRole('combobox', { name: '超魔选择' })
    const castButton = screen.getByRole('button', { name: '施放【魔法飞弹】' })
    const readyButton = screen.getByRole('button', { name: '准备【魔法飞弹】' })
    expect(castButton).toBeDisabled()
    expect(readyButton).toBeDisabled()
    fireEvent.change(choice, { target: { value: 'subtle' } })
    expect(castButton).toBeEnabled()
    expect(readyButton).toBeEnabled()
    expect(screen.getByText('确认施法时消耗 1 点，剩余 0 点。')).toBeInTheDocument()
    fireEvent.click(castButton)
    expect(cast).toHaveBeenCalledExactlyOnceWith(spell, 1, { metamagic: 'subtle', target_ids: ['e', 'e', 'e'] })
    fireEvent.click(readyButton)
    expect(props.onReady).toHaveBeenCalledExactlyOnceWith(spell, 1, 'e', { metamagic: 'subtle' })
    fireEvent.change(choice, { target: { value: '' } })
    expect(castButton).toBeDisabled()
    expect(readyButton).toBeDisabled()
    rerender(<SpellModal {...props} combat={{ entities: { ...props.combat.entities,
      p: { ...caster, class_resources: { ...caster.class_resources, sorcery_points: 0 } } } }} />)
    expect(within(choice).getByRole('option', { name: /精妙 · 1 点/ })).toBeDisabled()
  })
  it('blocks somatic casting and Ready from the shared snapshot then recovers after stowing', async () => {
    const spell = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage', casting_time: 'action',
      component_definition: { spell_id: '5e_2014:spell:magic-missile', components: ['V', 'S'] } }
    const hero = { id: 'p', char_class: 'Fighter', spell_material_status: { '5e_2014:spell:magic-missile': '姿势成分需要一只空手' } }
    const props = { spells: [spell], slots: { '1st': 2 }, quickPick: spell.name, playerId: 'p', selectedTarget: 'enemy',
      combat: { entities: { p: hero, enemy: { id: 'enemy', name: '敌人', is_enemy: true, hp_current: 20 } } },
      onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} />)
    await waitFor(() => expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled())
    expect(screen.getByRole('button', { name: '准备【魔法飞弹】' })).toBeDisabled()
    expect(screen.getAllByText(/姿势成分需要一只空手/).length).toBeGreaterThan(0)
    rerender(<SpellModal {...props} combat={{ entities: { ...props.combat.entities,
      p: { ...hero, spell_material_status: { '5e_2014:spell:magic-missile': null } } } }} />)
    await waitFor(() => expect(screen.getByRole('button', { name: /施放/ })).toBeEnabled())
    expect(screen.getByRole('button', { name: '准备【魔法飞弹】' })).toBeEnabled()
  })
  it('blocks missing materials for cast and Ready, then recovers from a fresh server snapshot', async () => {
    const spell = { name: '魔法护甲', name_en: 'Mage Armor', level: 1, type: 'utility', casting_time: 'action',
      material_component: { spell_id: '5e_2014:spell:mage-armor', label: '鞣制皮革',
        items: ['Cured Leather'], focus_classes: ['Wizard', 'Sorcerer'], consumed: false, cost_gp: 0 } }
    const hero = { id: 'p', char_class: 'Fighter', spell_material_status: { '5e_2014:spell:mage-armor': '缺少施法材料：鞣制皮革；可使用材料包。' } }
    const props = { spells: [spell], slots: { '1st': 2 }, quickPick: spell.name, playerId: 'p', selectedTarget: 'ally',
      combat: { entities: { p: hero, ally: { id: 'ally', name: '同伴', is_enemy: false, hp_current: 20 } } },
      onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} />)
    await waitFor(() => expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled())
    expect(screen.getByRole('button', { name: '准备【魔法护甲】' })).toBeDisabled()
    expect(screen.getByLabelText('施法材料 魔法护甲')).toHaveTextContent('缺少施法材料')
    rerender(<SpellModal {...props} combat={{ entities: { ...props.combat.entities,
      p: { ...hero, spell_material_status: { '5e_2014:spell:mage-armor': null } } } }} />)
    await waitFor(() => expect(screen.getByRole('button', { name: /施放/ })).toBeEnabled())
    expect(screen.getByRole('button', { name: '准备【魔法护甲】' })).toBeEnabled()
    expect(screen.getByLabelText('施法材料 魔法护甲')).toHaveTextContent('不消耗')
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))
    expect(props.onCast).toHaveBeenCalledTimes(1)
  })

  it('blocks stale casting and Ready when the current spell list no longer contains the selection', async () => {
    const spell = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage', casting_time: 'action' }
    const props = { slots: { '1st': 2 }, quickPick: spell.name, playerId: 'p', selectedTarget: 'e',
      combat: { entities: { p: { id: 'p' }, e: { id: 'e', hp_current: 20, is_enemy: true } } },
      onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
    const { rerender } = render(<SpellModal {...props} spells={[spell]} />)
    await waitFor(() => expect(screen.getByRole('button', { name: /施放/ })).toBeEnabled())
    rerender(<SpellModal {...props} spells={[]} identityIssues={['法术资料已变化，请核实。']} />)
    expect(screen.getByRole('alert')).toHaveTextContent('法术资料已变化')
    expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: '准备【魔法飞弹】' })).toBeDisabled()
    expect(props.onCast).not.toHaveBeenCalled()
  })

  it('selects quickened with a bonus-action preview and preserves the selected spell', async () => {
    const spell = { name:'魔法飞弹', name_en:'Magic Missile', level:1, type:'damage', casting_time:'action' }
    const onCast=vi.fn()
    render(<SpellModal spells={[spell]} slots={{'1st':2}} quickPick="魔法飞弹" playerId="p" selectedTarget="e"
      combat={{entities:{p:{id:'p', char_class:'Sorcerer', level:3, class_resources:{sorcery_points:3}}, e:{id:'e',hp_current:20,is_enemy:true}}}}
      onCast={onCast} onClose={vi.fn()} />)
    const select=await screen.findByRole('combobox',{name:'超魔选择'})
    fireEvent.change(select,{target:{value:'quickened'}})
    expect(screen.getByText('确认施法时消耗 2 点，剩余 1 点。')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button',{name:/施放/}))
    expect(onCast).toHaveBeenCalledWith(spell,1,{metamagic:'quickened', target_ids:['e','e','e']})
    expect(spell.casting_time).toBe('action')
  })

  it('preselects a quick-picked cantrip by localized name and casts it as a cantrip', async () => {
    const onCast = vi.fn()
    const onSpellHover = vi.fn()
    const fireBolt = {
      name: '火焰射线',
      name_en: 'Fire Bolt',
      level: 0,
      type: 'damage',
      damage: '1d10',
      desc: 'Make a ranged spell attack.',
    }

    render(
      <SpellModal
        spells={[fireBolt]}
        cantrips={['Fire Bolt']}
        slots={{}}
        quickPick="火焰射线"
        selectedTarget="enemy-1"
        playerId="hero-1"
        combat={{
          entities: {
            'hero-1': {
              id: 'hero-1',
              name: '法师',
              derived: { spell_attack_bonus: 5 },
            },
            'enemy-1': {
              id: 'enemy-1',
              name: '训练假人',
              hp_current: 7,
              ac: 13,
              conditions: ['restrained'],
              condition_durations: { restrained: 2 },
            },
          },
        }}
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={onSpellHover}
      />
    )

    const dialog = screen.getByRole('dialog', { name: '选择法术' })
    expect(dialog).toHaveClass('spell-modal-dialog')
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(dialog).toHaveAttribute('aria-labelledby', 'spell-modal-title')
    expect(dialog).toHaveAttribute('aria-describedby', 'spell-modal-cast-plan')
    expect(screen.getByRole('button', { name: '关闭施法面板' })).toHaveClass('spell-modal-close')

    await waitFor(() => {
      expect(onSpellHover).toHaveBeenCalledWith(fireBolt)
    })
    expect(screen.getByRole('region', { name: '施法计划' })).toHaveAttribute('id', 'spell-modal-cast-plan')
    const preflight = screen.getByLabelText('施法预检')
    expect(within(preflight).getByText('消耗')).toBeInTheDocument()
    expect(within(preflight).getByText('戏法')).toBeInTheDocument()
    expect(within(preflight).getByText('法攻 +5 · AC 13 · 8+ · 65%')).toBeInTheDocument()
    expect(within(preflight).getByText('训练假人')).toBeInTheDocument()
    expect(screen.getByText('戏法，无需法术位')).toBeInTheDocument()
    expect(screen.getAllByText('训练假人').length).toBeGreaterThan(0)
    expect(screen.getByText('AC 13 · d20 需 8+ · 约 65%')).toBeInTheDocument()
    const impacts = screen.getByLabelText('目标状态影响')
    expect(within(impacts).getByText('速度 0')).toHaveAttribute(
      'title',
      '移动速度降为 0。 来源：束缚 (2轮)。',
    )
    expect(within(impacts).getByText('受击优势')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))

    expect(onCast).toHaveBeenCalledWith(fireBolt, 1)
  })

  it('preselects a leveled quick pick by English name and keeps its spell level', async () => {
    const onCast = vi.fn()
    const cureWounds = {
      name: '治愈创伤',
      name_en: 'Cure Wounds',
      level: 1,
      type: 'heal',
      heal: '1d8',
    }

    render(
      <SpellModal
        spells={[cureWounds]}
        cantrips={[]}
        slots={{ '1st': 1 }}
        quickPick="cure-wounds"
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />
    )

    await screen.findByText('治愈创伤')
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))

    expect(onCast).toHaveBeenCalledWith(cureWounds, 1)
  })

  it('sends the exact Artificer Initiate Cure Wounds source, even with no ordinary slot', async () => {
    const cast = vi.fn()
    const ready = vi.fn()
    const spell = { name: '治愈创伤', name_en: 'Cure Wounds', level: 1, type: 'heal', heal: '1d8' }
    const actor = { id: 'caster', hp_current: 10, derived: { artificer_initiate_casting: { spell: spell.name,
      component_status: null, options: [{ level: 1, resource: 'artificer_initiate', remaining: 1 }],
    } } }
    const target = { id: 'target', hp_current: 1 }
    render(<SpellModal spells={[spell]} slots={{}} playerId={actor.id} selectedTarget={target.id}
      combat={{ entities: { caster: actor, target } }} quickPick="cure-wounds" onCast={cast} onReady={ready} />)
    expect(await screen.findByLabelText('治愈创伤资源')).toHaveValue('artificer_initiate')
    fireEvent.click(screen.getByRole('button', { name: '施放【治愈创伤】' }))
    expect(cast).toHaveBeenCalledExactlyOnceWith(spell, 1, { spell_resource: 'artificer_initiate' })
    const prepare = screen.getByRole('button', { name: '准备【治愈创伤】' })
    expect(prepare).toBeEnabled()
    fireEvent.click(prepare)
    expect(ready).toHaveBeenCalledExactlyOnceWith(spell, 1, target.id, { spell_resource: 'artificer_initiate' })
  })

  it('uses 30-foot range for Distant Cure Wounds and keeps the selected source', async () => {
    const cast = vi.fn()
    const spell = { name: '治愈创伤', name_en: 'Cure Wounds', level: 1, type: 'heal', range: 1,
      identity: { spell_id: '5e_2014:spell:cure-wounds' } }
    const actor = { id: 'caster', hp_current: 10, char_class: 'Sorcerer', level: 3,
      class_resources: { metamagic_known: ['distant'], sorcery_points: 1 },
      derived: { artificer_initiate_casting: { spell: spell.name, component_status: null,
        options: [{ level: 1, resource: 'artificer_initiate', remaining: 1 }],
      } } }
    const target = { id: 'target', hp_current: 1 }
    render(<SpellModal spells={[spell]} slots={{}} playerId={actor.id} selectedTarget={target.id}
      combat={{ entities: { caster: actor, target },
        entity_positions: { caster: { x: 0, y: 0, z: 0 }, target: { x: 6, y: 0, z: 30 } } }}
      quickPick="cure-wounds" onCast={cast} />)
    const submit = await screen.findByRole('button', { name: '施放【治愈创伤】' })
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByLabelText('超魔选择'), { target: { value: 'distant' } })
    expect(submit).toBeEnabled()
    fireEvent.click(submit)
    expect(cast).toHaveBeenCalledExactlyOnceWith(spell, 1, { spell_resource: 'artificer_initiate', metamagic: 'distant' })
  })

  it('selects two distinct touch targets and retains the second-rank Artificer Initiate resource', async () => {
    const cast = vi.fn()
    const spell = { name: '治愈创伤', name_en: 'Cure Wounds', level: 1, type: 'heal', range: 1,
      identity: { spell_id: '5e_2014:spell:cure-wounds' } }
    const caster = { id: 'caster', name: '施法者', hp_current: 10, char_class: 'Sorcerer', level: 3,
      class_resources: { metamagic_known: ['twinned'], sorcery_points: 2 },
      derived: { artificer_initiate_casting: { spell: spell.name, component_status: null,
        options: [{ level: 2, resource: 'artificer_initiate_slot', remaining: 1 }],
      } } }
    const target = { id: 'target', name: '伤员', hp_current: 1 }
    const far = { id: 'far', name: '高处同伴', hp_current: 1 }
    render(<SpellModal spells={[spell]} slots={{ '2nd': 1 }} playerId={caster.id} selectedTarget={target.id}
      combat={{ entities: { caster, target, far }, entity_positions: {
        caster: { x: 5, y: 5, z: 0 }, target: { x: 6, y: 5, z: 5 }, far: { x: 5, y: 5, z: 6 },
      } }} quickPick="cure-wounds" onCast={cast} />)
    await screen.findByRole('button', { name: '施放【治愈创伤】' })
    fireEvent.click(screen.getByRole('tab', { name: /^2 环法术/ }))
    fireEvent.click(screen.getByRole('option', { name: '选择 治愈创伤' }))
    const submit = screen.getByRole('button', { name: '施放【治愈创伤】' })
    expect(screen.getByRole('option', { name: '孪生 · 2 点 · 两个触及目标' })).toBeEnabled()
    fireEvent.change(screen.getByLabelText('超魔选择'), { target: { value: 'twinned' } })
    expect(submit).toBeDisabled()
    const second = screen.getByLabelText('第二个孪生目标')
    expect(within(second).queryByRole('option', { name: '伤员' })).toBeNull()
    expect(within(second).queryByRole('option', { name: '高处同伴' })).toBeNull()
    fireEvent.change(second, { target: { value: caster.id } })
    expect(submit).toBeEnabled()
    fireEvent.click(submit)
    expect(cast).toHaveBeenCalledExactlyOnceWith(spell, 2, {
      target_ids: [target.id, caster.id], metamagic: 'twinned', spell_resource: 'artificer_initiate_slot',
    })
  })

  it('explains why the cast button is disabled before selecting a spell', () => {
    const onCast = vi.fn()

    render(
      <SpellModal
        spells={[{
          name: '魔法飞弹',
          name_en: 'Magic Missile',
          level: 1,
          type: 'damage',
          damage: '1d4+1',
        }]}
        cantrips={[]}
        slots={{ '1st': 1 }}
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    const cast = screen.getByRole('button', { name: /^施放$/ })
    expect(cast).toBeDisabled()
    expect(cast).toHaveAttribute('title', '请选择法术')
    expect(screen.getByText('请选择法术')).toBeInTheDocument()

    fireEvent.click(cast)
    expect(onCast).not.toHaveBeenCalled()
  })

  it('explains unavailable spell slots and keeps those tabs disabled', () => {
    const onCast = vi.fn()

    render(
      <SpellModal
        spells={[{
          name: '魔法飞弹',
          name_en: 'Magic Missile',
          level: 1,
          type: 'damage',
          damage: '1d4+1',
        }]}
        cantrips={[]}
        slots={{ '1st': 0 }}
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    const firstLevelTab = screen.getByRole('tab', { name: '1 环法术，可用 0' })
    expect(firstLevelTab).toBeDisabled()
    expect(firstLevelTab).toHaveAttribute('title', '没有可用的 1 环法术位')
  })

  it('blocks target-based damage spells before a target is selected', () => {
    const onCast = vi.fn()

    render(
      <SpellModal
        spells={[{
          name: '魔法飞弹',
          name_en: 'Magic Missile',
          level: 1,
          type: 'damage',
          damage: '1d4+1',
        }]}
        cantrips={[]}
        slots={{ '1st': 1 }}
        selectedTarget={null}
        aoeHover={null}
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('tab', { name: '1 环法术，可用 1' }))
    fireEvent.click(screen.getByText('魔法飞弹'))
    const cast = screen.getByRole('button', { name: /^施放/ })
    expect(cast).toBeDisabled()
    expect(cast).toHaveAttribute('title', '请为第 1 枚飞弹选择目标')
    expect(screen.getAllByText('请为第 1 枚飞弹选择目标').length).toBeGreaterThan(0)

    fireEvent.click(cast)
    expect(onCast).not.toHaveBeenCalled()
  })

  it('blocks aoe spells until the battlefield has a hovered center point', () => {
    const onCast = vi.fn()

    render(
      <SpellModal
        spells={[{
          name: '火球术',
          name_en: 'Fireball',
          level: 3,
          type: 'damage',
          aoe: true,
          damage: '8d6',
        }]}
        cantrips={[]}
        slots={{ '3rd': 1 }}
        selectedTarget="enemy-1"
        aoeHover={null}
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('tab', { name: '3 环法术，可用 1' }))
    fireEvent.click(screen.getByText('火球术'))
    const cast = screen.getByRole('button', { name: /^施放/ })
    expect(cast).toBeDisabled()
    expect(cast).toHaveAttribute('title', '请先在战场上确认法术中心点')
    expect(screen.getAllByText('请先在战场上确认法术中心点').length).toBeGreaterThan(0)

    fireEvent.click(cast)
    expect(onCast).not.toHaveBeenCalled()
  })

  it('shows an AoE target breakdown and friendly-fire risk before casting', () => {
    const onResetAoeCenter = vi.fn()
    render(
      <SpellModal
        spells={[{
          name: 'Fireball',
          level: 3,
          type: 'damage',
          aoe: true,
          damage: '8d6',
          save: 'dex',
          half_on_save: true,
          desc: '20ft radius sphere',
        }]}
        cantrips={[]}
        slots={{ '3rd': 1 }}
        playerId="hero-1"
        selectedTarget="enemy-1"
        aoeHover="5_5"
        aoeLockedCenter="5_5"
        combat={{
          entities: {
            'hero-1': { id: 'hero-1', name: 'Wizard', is_enemy: false, hp_current: 20, derived: { spell_save_dc: 15 } },
            'enemy-1': { id: 'enemy-1', name: 'Goblin', is_enemy: true, hp_current: 7 },
            'ally-1': { id: 'ally-1', name: 'Companion', is_enemy: false, hp_current: 10 },
          },
          entity_positions: {
            'hero-1': { x: 5, y: 5 },
            'enemy-1': { x: 6, y: 5 },
            'ally-1': { x: 4, y: 5 },
          },
        }}
        onCast={vi.fn()}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
        onResetAoeCenter={onResetAoeCenter}
      />,
    )

    fireEvent.click(screen.getByRole('tab', { name: '3 环法术，可用 1' }))
    fireEvent.click(screen.getByText('Fireball'))

    const plan = screen.getByLabelText('施法计划')
    const preflight = screen.getByLabelText('施法预检')
    expect(within(preflight).getByText('3 环 · 1 -> 0')).toBeInTheDocument()
    expect(within(preflight).getByText('已锁定 · 中心 5, 5')).toBeInTheDocument()
    expect(within(preflight).getByText('当前可见生物 3')).toBeInTheDocument()
    expect(within(preflight).getByText('敏捷豁免 · DC 15 · 成功减半')).toBeInTheDocument()
    expect(within(plan).getAllByText('敏捷豁免 · DC 15 · 成功减半').length).toBeGreaterThanOrEqual(2)
    expect(within(plan).getAllByText('已锁定 · 中心 5, 5').length).toBeGreaterThanOrEqual(2)
    expect(within(plan).getByText('敌方')).toBeInTheDocument()
    expect(within(plan).getByText('Goblin')).toBeInTheDocument()
    expect(within(plan).getByText('友方')).toBeInTheDocument()
    expect(within(plan).getByText('Companion')).toBeInTheDocument()
    expect(within(plan).getAllByText('自身').length).toBeGreaterThanOrEqual(1)
    expect(within(plan).getByText('Wizard')).toBeInTheDocument()
    const breakdown = screen.getByLabelText('范围目标统计')
    expect(within(breakdown).getByText('敌方 1')).toBeInTheDocument()
    expect(within(breakdown).getByText('友方 1')).toBeInTheDocument()
    expect(within(breakdown).getByText('自身')).toBeInTheDocument()
    expect(within(breakdown).getByText('误伤风险')).toBeInTheDocument()
    const warnings = screen.getByLabelText('范围战术提醒')
    expect(within(warnings).getByText('误伤')).toBeInTheDocument()
    expect(within(warnings).getByText('伤害范围包含友方或施法者：Companion、Wizard')).toBeInTheDocument()

    const placementActions = screen.getByLabelText('范围落点操作')
    fireEvent.click(within(placementActions).getByRole('button', { name: '重新选择落点' }))
    expect(onResetAoeCenter).toHaveBeenCalled()
  })

  it('shows selected target saving throw odds before confirming a save spell', async () => {
    const onSpellHover = vi.fn()
    const sacredFlame = {
      name: 'Sacred Flame',
      level: 0,
      type: 'damage',
      target_type: 'enemy',
      damage: '1d8',
      save: 'dex',
    }

    render(
      <SpellModal
        spells={[sacredFlame]}
        cantrips={['Sacred Flame']}
        slots={{}}
        quickPick="Sacred Flame"
        selectedTarget="enemy-1"
        playerId="hero-1"
        combat={{
          entities: {
            'hero-1': { id: 'hero-1', name: 'Cleric', derived: { spell_save_dc: 14 } },
            'enemy-1': {
              id: 'enemy-1',
              name: 'Cultist',
              is_enemy: true,
              hp_current: 7,
              derived: { saving_throws: { dex: 5 } },
            },
          },
        }}
        onCast={vi.fn()}
        onClose={vi.fn()}
        onSpellHover={onSpellHover}
      />,
    )

    await waitFor(() => {
      expect(onSpellHover).toHaveBeenCalledWith(sacredFlame)
    })

    const plan = screen.getByLabelText('施法计划')
    const preflight = screen.getByLabelText('施法预检')
    expect(within(preflight).getByText('敏捷豁免 · DC 14 · 9+ · 60%通过 · 成功规避/减轻')).toBeInTheDocument()
    expect(within(plan).getByText('目标豁免')).toBeInTheDocument()
    expect(within(plan).getByText('敏捷豁免 +5 · d20 需 9+ · 约 60%通过')).toBeInTheDocument()
  })

  it('shows a Bardic spell-save toggle for selected save targets with an unused die', async () => {
    const onToggleBardicSpellSave = vi.fn()
    const sacredFlame = {
      name: 'Sacred Flame',
      level: 0,
      type: 'damage',
      target_type: 'enemy',
      damage: '1d8',
      save: 'dex',
    }

    render(
      <SpellModal
        spells={[sacredFlame]}
        cantrips={['Sacred Flame']}
        slots={{}}
        quickPick="Sacred Flame"
        selectedTarget="ally-1"
        playerId="hero-1"
        combat={{
          entities: {
            'hero-1': { id: 'hero-1', name: 'Cleric', derived: { spell_save_dc: 14 } },
            'ally-1': {
              id: 'ally-1',
              name: 'Bardic Target',
              is_enemy: false,
              hp_current: 12,
              derived: { saving_throws: { dex: 0 } },
              class_resources: {
                bardic_inspiration: { die: 'd8', uses_remaining: 1 },
              },
            },
          },
        }}
        useBardicSpellSave
        onToggleBardicSpellSave={onToggleBardicSpellSave}
        onCast={vi.fn()}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    const bardic = await screen.findByRole('button', { name: 'Bardic ON · d8' })
    expect(bardic).toHaveAttribute('aria-pressed', 'true')
    expect(bardic).toHaveClass('spell-modal-bardic-toggle')
    expect(bardic).toHaveAttribute('data-active', 'true')
    fireEvent.click(bardic)
    expect(onToggleBardicSpellSave).toHaveBeenCalledTimes(1)
  })

  it('closes when the backdrop or close button is used', () => {
    const onClose = vi.fn()

    render(
      <SpellModal
        spells={[]}
        cantrips={[]}
        slots={{}}
        onCast={vi.fn()}
        onClose={onClose}
        onSpellHover={vi.fn()}
      />,
    )

    const dialog = screen.getByRole('dialog', { name: '选择法术' })
    fireEvent.click(screen.getByRole('button', { name: '关闭施法面板' }))
    expect(onClose).toHaveBeenCalledTimes(1)

    fireEvent.click(dialog.parentElement)
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('blocks healing spells when an enemy is selected', () => {
    const onCast = vi.fn()

    render(
      <SpellModal
        spells={[{
          name: 'Cure Wounds',
          level: 1,
          type: 'heal',
          target_type: 'ally',
          heal: '1d8',
        }]}
        cantrips={[]}
        slots={{ '1st': 1 }}
        selectedTarget="enemy-1"
        playerId="hero-1"
        combat={{
          entities: {
            'hero-1': { id: 'hero-1', is_enemy: false, hp_current: 8 },
            'enemy-1': { id: 'enemy-1', is_enemy: true, hp_current: 7 },
          },
        }}
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('tab', { name: '1 环法术，可用 1' }))
    fireEvent.click(screen.getByText('Cure Wounds'))

    const cast = screen.getByRole('button', { name: /施放/ })
    expect(cast).toBeDisabled()
    expect(cast).toHaveAttribute('title', '请选择队友或自己作为法术目标')
    expect(screen.getAllByText('请选择队友或自己作为法术目标').length).toBeGreaterThan(0)
    fireEvent.click(cast)
    expect(onCast).not.toHaveBeenCalled()
  })

  it('enables a Magic Initiate spell without ordinary spell slots', () => {
    const onCast = vi.fn()
    const shield = {
      name: 'Shield',
      level: 1,
      type: 'utility',
    }

    render(
      <SpellModal
        spells={[shield]}
        cantrips={[]}
        slots={{ '1st': 0 }}
        playerId="hero-1"
        combat={{
          entities: {
            'hero-1': {
              id: 'hero-1',
              feats: [{ name: 'Magic Initiate', spell: 'Shield' }],
              class_resources: { magic_initiate_spell_uses_remaining: 1 },
            },
          },
        }}
        onCast={onCast}
        onClose={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    const firstLevelTab = screen.getByRole('tab', { name: '1 环法术，可用 1' })
    expect(firstLevelTab).not.toBeDisabled()
    fireEvent.click(firstLevelTab)
    fireEvent.click(screen.getByText('Shield'))
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))

    expect(onCast).toHaveBeenCalledWith(shield, 1)
  })
})
