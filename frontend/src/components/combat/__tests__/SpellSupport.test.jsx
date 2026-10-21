import { afterEach, describe, it, expect, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import SpellModal from '../SpellModal'
import CharacterCreateStepSpellsKnown from '../../character-create/CharacterCreateStepSpellsKnown'

afterEach(cleanup)
const support = { status: 'unsupported', label: '未支持', combat_mode: 'unavailable',
  summary: '瞬移落点尚未接入战场，暂不能在战斗中施放。', limitations: [] }

describe('spell implementation scope', () => {
  it('shows why a selected spell cannot be cast even with a slot and target', () => {
    const onCast = vi.fn()
    render(<SpellModal spells={[{name: '迷踪步', level: 2, type: 'utility', support}]}
      slots={{'2nd': 1}} quickPick="迷踪步" selectedTarget="hero" playerId="hero"
      combat={{entities: {hero: {name: 'Hero', is_enemy: false}}}} onCast={onCast} onClose={() => {}} />)
    expect(screen.getByText('未支持')).toBeInTheDocument()
    const cast = screen.getByRole('button', {name: '施放【迷踪步】'})
    expect(cast).toBeDisabled()
    expect(cast).toHaveAttribute('title', support.summary)
    expect(screen.getByText('本次不会消耗动作或法术位')).toBeInTheDocument()
    fireEvent.click(cast)
    expect(onCast).not.toHaveBeenCalled()
  })

  it('retains learned choices and explains limits before character creation', () => {
    const toggle = vi.fn()
    render(<CharacterCreateStepSpellsKnown spellCount={1} chosenSpells={['迷踪步']}
      availableSpells={['迷踪步']} toggleSpell={toggle} supportCatalog={{'迷踪步': support}} />)
    expect(screen.getByText(support.summary)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('listitem', {name: 'Known spell 迷踪步'}))
    expect(toggle).toHaveBeenCalledWith('迷踪步')
  })
})
