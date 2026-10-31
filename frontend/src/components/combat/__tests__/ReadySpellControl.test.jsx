import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ReadySpellControl from '../ReadySpellControl'

const ray = { name: '灼热射线', name_en: 'Scorching Ray', level: 2, type: 'damage', casting_time: 'action' }
const base = { spell: ray, level: 2, targetId: 'foe', playerId: 'hero', slots: { '2nd': 1 },
  combat: { entities: { hero: { name: '法师', concentration: 'Web' }, foe: { name: '守卫', hp_current: 30 } } } }

describe('Ready spell declaration', () => {
  it.each([
    [{ targetId: null }, '触发目标'],
    [{ slots: {} }, '法术位'],
    [{ metamagic: 'quickened' }, '超魔组合'],
    [{ spell: { ...ray, casting_time: 'bonus_action' } }, '一个动作'],
    [{ spell: { ...ray, aoe: true } }, '单个触发目标'],
    [{ spell: { ...ray, aoe: true }, targetId: null }, '单个触发目标'],
    [{ disabled: true }, '当前操作'],
    [{ combat: { ...base.combat, turn_states: { hero: { action_used: true } } } }, '动作已使用'],
    [{ combat: { ...base.combat, turn_states: { hero: { bonus_spell_cast: true } } } }, '动作戏法'],
  ])('explains why the current declaration is unavailable', (change, explanation) => {
    render(<ReadySpellControl {...base} {...change} onReady={vi.fn()} />)
    expect(screen.getByRole('button', { name: '准备【灼热射线】' })).toBeDisabled()
    expect(screen.getByRole('button')).toHaveAttribute('title', expect.stringContaining(explanation))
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
