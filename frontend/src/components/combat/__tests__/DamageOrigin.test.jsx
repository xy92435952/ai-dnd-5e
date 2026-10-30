import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ReactionPrompt from '../ReactionPrompt'
import { buildCombatLogView } from '../../../utils/combatLog'

const component = { damage_type: 'slashing', damage_before_resistance: 9,
  damage_after_resistance: 9, unverified_origin_damage: 9 }
const warning = '挥砍中有 9 点伤害未注明是否属于魔法；此次未套用要求非魔法来源的防护。'

describe('unknown damage origin evidence', () => {
  it.each(['root', 'incoming'])('shows the server explanation in persisted %s combat logs', shape => {
    const evidence = { damage_resolution_components: [component] }
    const result = buildCombatLogView({ dice_result: { target_id: 'foe', damage: 9,
      ...(shape === 'root' ? evidence : { incoming_attack: evidence }) } })
    const entries = result.sections.find(section => section.kind === 'dice').items
    expect(entries).toContain(warning)
    expect(entries).toContain('挥砍：9 → 9')
    expect(entries.filter(item => item.includes('未注明'))).toHaveLength(1)
  })
  it.each([0, -1, null, undefined, '9'])('does not invent a warning for invalid or absent evidence %s', amount => {
    const result = buildCombatLogView({ dice_result: {
      damage_resolution_components: [{ ...component, unverified_origin_damage: amount }] } })
    expect(JSON.stringify(result)).not.toContain('未注明')
  })
  it('keeps a persisted hazard explanation after adapting its dice display', () => {
    const result = buildCombatLogView({ dice_result: { hazard: { damage: 9, damage_type: 'slashing',
      target_name: '同伴', damage_resolution_components: [component] } } })
    expect(result.sections.find(section => section.kind === 'dice').items).toContain(warning)
  })
  it.each(['target_results', 'special'])('labels each %s target without conflating their sources', shape => {
    const targets = [{ target_id: 'a', target_name: '同伴', damage_resolution_components: [component] },
      { target_id: 'b', target_name: '敌人', damage_resolution_components: [{ ...component, unverified_origin_damage: 4 }] },
      { target_id: 'c', target_name: '普通目标' }]
    const dice = shape === 'special' ? { special: { targets } } : { target_results: targets, aoe_results: targets }
    const result = buildCombatLogView({ dice_result: dice })
    const entries = result.sections.find(section => section.kind === 'dice').items
    expect(entries.filter(item => item.includes('未注明'))).toHaveLength(2)
    expect(entries).toContain(`同伴：${warning}`)
    expect(entries).toContain('敌人：挥砍中有 4 点伤害未注明是否属于魔法；此次未套用要求非魔法来源的防护。')
  })
  it('shows uncertainty before choosing a reaction and hides it from other controllers', () => {
    const prompt = { reactor_character_id: 'hero', attacker_id: 'foe', pending_reaction_id: 'original-hit',
      resolution_stage: 'before_damage', incoming_damage: 9, damage_without_reaction: 9,
      options: [{ type: 'uncanny_dodge', label: '灵巧闪避' }], damage_resolution_components: [component] }
    const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="hero" onReact={vi.fn()} />)
    expect(screen.getByText(warning)).toBeVisible()
    view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="other" onReact={vi.fn()} />)
    expect(screen.queryByText(warning)).not.toBeInTheDocument()
  })
})
