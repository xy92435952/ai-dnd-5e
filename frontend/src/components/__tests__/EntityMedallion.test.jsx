import { describe, expect, it } from 'vitest'
import { fireEvent, render } from '@testing-library/react'
import EntityMedallion from '../EntityMedallion'
import { entityVisual, buildCombatTokenLabels } from '../../utils/entityVisual'
import catalog from '../../data/spriteCatalog.json'
import publicCatalog from '../../../public/sprites/_INDEX.json'

describe('entity artwork identity', () => {
  it('uses recognized classes and preserves neutral custom characters without name-based guesses', () => {
    expect(entityVisual({ char_class: ' 法师 ' })).toEqual({ crest: 'wizard', sprite: 'wizard' })
    expect(entityVisual({ name: 'Wizard', char_class: '星辰守望者' })).toEqual({ crest: 'unknown', sprite: null })
    expect(entityVisual({ is_enemy: true, name: 'Goblin', char_class: 'wizard' })).toEqual({ crest: 'enemy', sprite: null })
    for (const sprite of ['../../secrets', 'https://example.invalid/a.png', 'constructor', '__proto__']) {
      expect(entityVisual({ is_enemy: true, sprite }).sprite).toBeNull()
    }
    expect(catalog).toEqual(publicCatalog)
  })
  it('falls back on failed known images and displays a new entity without carrying the error', () => {
    const { container, rerender } = render(<EntityMedallion entity={{ is_enemy: true, sprite: 'goblin' }} />)
    expect(container.querySelector('img')).toHaveAttribute('src', '/sprites/goblin.png')
    fireEvent.error(container.querySelector('img'))
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('.crest')).toBeInTheDocument()
    rerender(<EntityMedallion entity={{ is_enemy: true, sprite: 'wolf' }} lifeState="stable" />)
    expect(container.querySelector('img')).toHaveAttribute('src', '/sprites/wolf.png')
    expect(container.querySelector('[data-mark="stable"]')).toBeInTheDocument()
    expect(container.firstChild).toHaveAttribute('aria-hidden', 'true')
  })
  it('keeps combat labels consistent when snapshot or turn order changes', () => {
    const hero = { name: 'Same name' }, enemy = { name: 'Same name', is_enemy: true }
    const initial = buildCombatTokenLabels({ z: hero, b: enemy, a: hero, y: enemy })
    expect(initial).toEqual({ a: 'A1', b: 'E1', y: 'E2', z: 'A2' })
    expect(buildCombatTokenLabels({ y: { ...enemy, hp_current: 0 }, a: hero, b: enemy, z: hero })).toEqual(initial)
  })
})
