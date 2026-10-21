import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import SubclassChoiceFields from '../SubclassChoiceFields'
import { availableSubclassChoices } from '../../utils/subclassChoices'

const definition = { level: 3, label: '猎物克星', default: 'colossus_slayer', options: [
  { id: 'colossus_slayer', label: '巨像屠夫' }, { id: 'horde_breaker', label: '灭族者' },
] }
const catalog = { Ranger: { Hunter: { hunter_prey: definition } } }

describe('subclass growth choices', () => {
  it('hides locked, unrelated and already chosen stages', () => {
    expect(availableSubclassChoices(catalog, 'Ranger', 'Hunter', 2)).toEqual([])
    expect(availableSubclassChoices(catalog, 'Fighter', 'Hunter', 20)).toEqual([])
    expect(availableSubclassChoices(catalog, 'Ranger', 'Hunter', 4, { hunter_prey: 'horde_breaker' })).toEqual([])
  })
  it('shows the preset and records a player-selected alternative', () => {
    const onChange = vi.fn()
    render(<SubclassChoiceFields choices={availableSubclassChoices(catalog, 'Ranger', 'Hunter', 3)} onChange={onChange} />)
    expect(screen.getByLabelText('猎物克星')).toHaveValue('colossus_slayer')
    fireEvent.change(screen.getByLabelText('猎物克星'), { target: { value: 'horde_breaker' } })
    expect(onChange).toHaveBeenCalledWith({ hunter_prey: 'horde_breaker' })
  })
})
