import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ReadySpellControl from '../ReadySpellControl'

const ray = { name: '灼热射线', name_en: 'Scorching Ray', level: 2, type: 'damage', casting_time: 'action' }
const base = { spell: ray, level: 2, targetId: 'foe', playerId: 'hero', slots: { '2nd': 1 },
  combat: { entities: { hero: { name: '法师', concentration: 'Web' }, foe: { name: '守卫', hp_current: 30 } } } }
const rayId = '5e_2014:spell:scorching-ray'
const auditedRay = { ...ray, component_definition: { spell_id: rayId, components: ['V', 'S'] } }
const subtleCaster = { name: '术士', char_class: 'Sorcerer', level: 3, conditions: ['silenced'],
  class_resources: { sorcery_points: 1, metamagic_known: ['subtle', 'extended'] },
  spell_material_status: { [rayId]: '此法术需要言语成分' }, spell_subtle_material_status: { [rayId]: null } }

describe('Ready spell declaration', () => {
  it('pays the actual rank for Twinned Cure Wounds and defers recipient choice', () => {
    const onReady = vi.fn()
    const spell = { name: '治愈创伤', name_en: 'Cure Wounds', level: 1, type: 'heal', range: 1, casting_time: 'action' }
    const actor = points => ({ name: '术士', char_class: 'Sorcerer', level: 3,
      class_resources: { sorcery_points: points, metamagic_known: ['twinned'] } })
    const makeCombat = points => ({ entities: { ...base.combat.entities, hero: actor(points) },
      entity_positions: { hero: { x: 4, y: 5 }, foe: { x: 9, y: 5 } } })
    const view = render(<ReadySpellControl {...base} spell={spell} metamagic="twinned" combat={makeCombat(1)} onReady={onReady} />)
    const button = screen.getByRole('button', { name: '准备【治愈创伤】' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', '术法点不足')
    view.rerender(<ReadySpellControl {...base} spell={spell} metamagic="twinned" combat={makeCombat(2)} onReady={onReady} />)
    expect(button).toBeEnabled()
    expect(screen.getByText(/另消耗 2 点术法点/)).toHaveTextContent('移动生物只负责触发')
    fireEvent.click(button)
    expect(onReady).toHaveBeenCalledExactlyOnceWith(spell, 2, 'foe', { metamagic: 'twinned' })
  })
  it('keeps an exact visible movement trigger separate from the Minor Illusion placement', () => {
    const onReady = vi.fn()
    const spell = { name: '次级幻象', name_en: 'Minor Illusion', level: 0, casting_time: 'action' }
    const placement = { mode: 'image', option_id: 'chest', point: { x: 7, y: 5, z: 0 } }
    render(<ReadySpellControl {...base} spell={spell} level={0} illusionPlacement={placement} onReady={onReady} />)
    const condition = screen.getByRole('combobox', { name: '准备触发条件' })
    const ready = screen.getByRole('button', { name: '准备【次级幻象】' })
    fireEvent.change(condition, { target: { value: 'enters_reach' } })
    fireEvent.click(ready)
    expect(onReady).toHaveBeenLastCalledWith(spell, 0, 'foe',
      { illusion_placement: placement, trigger_match: 'enters_reach' })
    fireEvent.change(condition, { target: { value: 'enters_square' } })
    expect(ready).toBeDisabled()
    fireEvent.change(screen.getByRole('spinbutton', { name: '触发横格' }), { target: { value: '20' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: '触发纵格' }), { target: { value: '5' } })
    expect(ready).toBeDisabled()
    fireEvent.change(screen.getByRole('spinbutton', { name: '触发横格' }), { target: { value: '2' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: '触发高度（尺）' }), { target: { value: '6.5' } })
    fireEvent.click(ready)
    expect(onReady).toHaveBeenLastCalledWith(spell, 0, 'foe', {
      illusion_placement: placement, trigger_match: 'enters_square', trigger_square: { x: 2, y: 5, z: 6.5 },
    })
  })
  it('sends a Dodge trigger with the appearance and without movement fields', () => {
    const onReady = vi.fn()
    const spell = { name: '次级幻象', name_en: 'Minor Illusion', level: 0, casting_time: 'action' }
    const placement = { mode: 'image', option_id: 'chest', point: { x: 7, y: 5, z: 0 } }
    render(<ReadySpellControl {...base} spell={spell} level={0} illusionPlacement={placement} onReady={onReady} />)
    fireEvent.change(screen.getByRole('combobox', { name: '准备触发条件' }), { target: { value: 'target_dodges' } })
    fireEvent.click(screen.getByRole('button', { name: '准备【次级幻象】' }))
    expect(onReady).toHaveBeenCalledExactlyOnceWith(spell, 0, 'foe',
      { illusion_placement: placement, trigger: 'target_dodges' })
  })
  it('readies an Extended Disguise Self with the original appearance choice', () => {
    const onReady = vi.fn()
    const spell = { name: '易容术', name_en: 'Disguise Self', level: 1, range: 'self', casting_time: 'action' }
    const disguise = { appearance: { height_inches: 0, build: 'same', outfit: 'formal' }, resource: 'slot' }
    const caster = { ...subtleCaster, conditions: [] }
    const props = { ...base, spell, level: 1, slots: { '1st': 1 }, disguiseCast: disguise, onReady }
    const makeCombat = actor => ({ entities: { ...base.combat.entities, hero: actor } })
    const view = render(<ReadySpellControl {...props} metamagic="extended" combat={makeCombat(caster)} />)
    const button = screen.getByRole('button', { name: '准备【易容术】' })
    fireEvent.click(button)
    expect(onReady).toHaveBeenCalledExactlyOnceWith(spell, 1, 'foe', {
      disguise_cast: disguise, metamagic: 'extended',
    })
    view.rerender(<ReadySpellControl {...props} metamagic="extended" combat={makeCombat({
      ...caster, class_resources: { ...caster.class_resources, sorcery_points: 0 },
    })} />)
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', '术法点不足')
  })

  it('declares a fixed Slow cube independently of the move trigger', () => {
    const ready = vi.fn()
    const spell = { name: '缓慢术', name_en: 'Slow', level: 3, type: 'control', aoe: true, casting_time: 'action' }
    const props = { ...base, spell, level: 3, slots: { '3rd': 1 }, onReady: ready }
    const view = render(<ReadySpellControl {...props} />)
    expect(screen.getByRole('button', { name: '准备【缓慢术】' })).toBeDisabled()
    view.rerender(<ReadySpellControl {...props} aoeCenter="9_5_40:top" areaIncludeOrigin />)
    expect(screen.getByText(/移动生物只负责触发/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '准备【缓慢术】' }))
    expect(ready).toHaveBeenCalledExactlyOnceWith(spell, 3, 'foe',
      { aoe_center: '9_5_40:top', area_include_origin: true })
  })

  it.each([
    [{ targetId: null }, '触发目标'],
    [{ slots: {} }, '法术位'],
    [{ metamagic: 'quickened' }, '仅支持精妙超魔'],
    [{ metamagic: 'extended' }, '仅支持精妙超魔'],
    [{ spell: { ...ray, casting_time: 'bonus_action' } }, '一个动作'],
    [{ spell: { ...ray, aoe: true } }, '单个触发目标'],
    [{ spell: { ...ray, aoe: true }, targetId: null }, '单个触发目标'],
    [{ disabled: true }, '当前操作'],
    [{ combat: { ...base.combat, turn_states: { hero: { action_used: true } } } }, '动作已使用'],
    [{ combat: { ...base.combat, turn_states: { hero: { bonus_spell_cast: true } } } }, '动作戏法'],
  ])('explains why declaration case %# is unavailable', (change, explanation) => {
    render(<ReadySpellControl {...base} {...change} onReady={vi.fn()} />)
    expect(screen.getByRole('button', { name: '准备【灼热射线】' })).toBeDisabled()
    expect(screen.getByRole('button')).toHaveAttribute('title', expect.stringContaining(explanation))
  })

  it.each([
    [{ class_resources: { sorcery_points: 0, metamagic_known: ['subtle', 'extended'] } }, '术法点不足'],
    [{ class_resources: { sorcery_points: 2, metamagic_known: ['quickened', 'extended'] } }, '尚未学会精妙法术'],
    [{ spell_subtle_material_status: undefined }, '此法术需要言语成分'],
    [{ spell_casting_block_reason: '没有重甲熟练，不能施法' }, '没有重甲熟练'],
    [{ class_resources: { wild_shape_active: true, sorcery_points: 2, metamagic_known: ['subtle', 'extended'] } }, '野性变身'],
  ])('keeps Subtle eligibility grounded in the caster and current snapshot (%#)', (change, explanation) => {
    render(<ReadySpellControl {...base} spell={auditedRay} metamagic="subtle" onReady={vi.fn()}
      combat={{ entities: { ...base.combat.entities, hero: { ...subtleCaster, ...change } } }} />)
    const button = screen.getByRole('button', { name: '准备【灼热射线】' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', expect.stringContaining(explanation))
  })

  it('preserves the trigger and ray mode of a paid Subtle declaration', () => {
    const ready = vi.fn()
    render(<ReadySpellControl {...base} spell={auditedRay} metamagic="subtle" rayTargeting="sequential" onReady={ready}
      combat={{ entities: { ...base.combat.entities, hero: subtleCaster } }} />)
    expect(screen.getByText(/另消耗 1 点术法点/)).toHaveTextContent('无法被察觉或反制')
    fireEvent.click(screen.getByRole('button', { name: '准备【灼热射线】' }))
    expect(ready).toHaveBeenCalledExactlyOnceWith(auditedRay, 2, 'foe', { metamagic: 'subtle', ray_targeting: 'sequential' })
  })

  it('explains the held slot and replacement of existing concentration', () => {
    const ready = vi.fn()
    render(<ReadySpellControl {...base} onReady={ready} />)
    expect(screen.getByText(/全部 3 束射线集中该目标/)).toHaveTextContent('这会结束当前专注')
    fireEvent.click(screen.getByRole('button'))
    expect(ready).toHaveBeenCalledWith(ray, 2, 'foe')
  })

  it('keeps a cantrip at level zero without requiring a spell slot', () => {
    const ready = vi.fn(), spell = { ...ray, name: '火焰射线', name_en: 'Fire Bolt', level: 0 }
    render(<ReadySpellControl {...base} spell={spell} level={0} slots={{}} onReady={ready} />)
    fireEvent.click(screen.getByRole('button'))
    expect(ready).toHaveBeenCalledWith(spell, 0, 'foe')
  })
})
