import { describe, expect, it, vi } from 'vitest'
import { render } from '@testing-library/react'
import IsoUnit from '../IsoUnit'
vi.mock('../../Sprite', () => ({ default: ({ kind }) => <i data-sprite={kind} /> }))

describe('battlefield token identity and state', () => {
  it('does not invent a creature sprite and keeps current and selected marks separate', () => {
    const { container, rerender } = render(<IsoUnit ent={{ name: 'Unknown', is_enemy: true, hp_current: 8, hp_max: 8 }} entId="e" playerId="p" tokenLabel="E1" isCurTurn isTarget />)
    expect(container.querySelector('[data-sprite]')).toBeNull()
    expect(container.querySelector('[data-crest="enemy"]')).toBeInTheDocument()
    expect(container.querySelector('[data-mark="current"]')).toBeInTheDocument()
    expect(container.querySelector('[data-mark="target"]')).toBeInTheDocument()
    expect(container.querySelector('.iso-token-code')).toHaveTextContent('E1')
    rerender(<IsoUnit ent={{ char_class: '法师', hp_current: 2, hp_max: 8 }} entId="p" playerId="p" tokenLabel="A1" />)
    expect(container.querySelector('[data-sprite="wizard"]')).toBeInTheDocument()
    expect(container.querySelector('[data-mark="current"]')).toBeNull()
    expect(container.querySelector('[data-mark="target"]')).toBeNull()
  })
  it('uses actual living state for a dying ally and a defeated enemy', () => {
    const { container, rerender } = render(<IsoUnit ent={{ hp_current: 0, hp_max: 10, is_player: true, death_saves: { successes: 1, failures: 0 } }} entId="p" playerId="p" />)
    expect(container.querySelector('.token-life-marker [data-mark="dying"]')).toBeInTheDocument()
    rerender(<IsoUnit ent={{ hp_current: 0, hp_max: 10, is_enemy: true }} entId="e" playerId="p" />)
    expect(container.querySelector('.token-life-marker [data-mark="dead"]')).toBeInTheDocument()
  })
})
