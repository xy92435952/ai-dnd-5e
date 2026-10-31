import { afterEach, describe, it, expect, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import SpellModal from '../SpellModal'
import CharacterCreateStepSpellsKnown from '../../character-create/CharacterCreateStepSpellsKnown'

afterEach(cleanup)
const support = { status: 'unsupported', label: '未支持', combat_mode: 'unavailable',
  summary: '瞬移落点尚未接入战场，暂不能在战斗中施放。', limitations: [] }

describe('spell implementation scope', () => {
  it('opens the minute-casting panel without submitting an instant or ready spell', () => {
    const onCast = vi.fn(), onReady = vi.fn(), onClose = vi.fn(), opened = vi.fn()
    window.addEventListener('open-long-casting', opened)
    const spell = { name: '修复术', name_en: 'Mending', level: 0, type: 'utility', casting_time: '1 minute',
      support: { status: 'simplified', label: '简化支持', combat_mode: 'long_casting', summary: '一分钟修复' } }
    render(<SpellModal spells={[spell]} cantrips={['修复术']} quickPick="修复术" selectedTarget="enemy" playerId="hero"
      combat={{ entities: { hero: { name: 'Hero', char_class: 'Sorcerer', class_resources: { sorcery_points: 3 } }, enemy: { name: 'Enemy' } } }}
      onCast={onCast} onReady={onReady} onClose={onClose} />)
    expect(screen.queryByRole('button', { name: '施放【修复术】' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '准备【修复术】' })).toBeDisabled()
    expect(screen.queryByLabelText('超魔选择')).not.toBeInTheDocument()
    expect(screen.getByText('1 分钟 · 每轮一个动作 · 期间专注')).toBeInTheDocument()
    expect(screen.getByText('施法期间专注')).toBeInTheDocument()
    expect(screen.getByText('在修复面板选破损')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '打开修复术面板' }))
    expect(onClose).toHaveBeenCalledOnce()
    expect(opened).toHaveBeenCalledOnce()
    expect(opened.mock.calls[0][0].detail).toEqual({ characterId: 'hero' })
    expect(onCast).not.toHaveBeenCalled()
    expect(onReady).not.toHaveBeenCalled()
    window.removeEventListener('open-long-casting', opened)
  })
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
