import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import AdventurePartyHud from '../AdventurePartyHud'

describe('AdventurePartyHud', () => {
  it('shows a server-reported location absence without disclosing the destination or hiding the sheet', () => {
    const onOpenCharacter = vi.fn()
    render(<AdventurePartyHud activeId="away" onOpenCharacter={onOpenCharacter} allMembers={[{
      id: 'away', name: 'Far friend', hp_current: 5, hp_max: 20,
      presence: { present: false, status: 'elsewhere', reason: null },
    }]} />)
    const sheet = screen.getByRole('button', { name: /Far friend.*不在当前场景/ })
    expect(sheet).toBeEnabled()
    expect(sheet).not.toHaveAttribute('aria-current')
    fireEvent.click(sheet)
    expect(onOpenCharacter).toHaveBeenCalledWith('away')
  })

  it.each(['active', 'return_pending', 'departed'])('keeps an absent %s member inspectable without making them the current actor', status => {
    const onOpenCharacter = vi.fn()
    const label = status === 'active' ? '暂时放逐' : status === 'return_pending' ? '等待返场空格' : '已放逐离场'
    render(<AdventurePartyHud activeId="away" onOpenCharacter={onOpenCharacter} allMembers={[{
      id: 'away', name: 'Lost friend', hp_current: 20, hp_max: 20, isPlayer: true,
      class_resources: { [status === 'departed' ? 'world_presence' : 'banishment']: { status } },
    }]} />)
    const sheet = screen.getByRole('button', { name: new RegExp(`Lost friend.*${label}`) })
    expect(sheet).toBeEnabled()
    expect(sheet).not.toHaveAttribute('aria-current')
    expect(sheet).toHaveAttribute('title', expect.stringContaining('角色仍在队伍中'))
    expect(screen.getByText(`${label} · 不在当前场景`)).toBeInTheDocument()
    fireEvent.click(sheet)
    expect(onOpenCharacter).toHaveBeenCalledWith('away')
  })

  it('exposes party health and character-sheet actions as a named status list', () => {
    const onOpenCharacter = vi.fn()

    render(
      <AdventurePartyHud
        allMembers={[
          {
            id: 'char-1',
            name: 'Tired Hero',
            char_class: 'Fighter',
            hp_current: 6,
            hp_max: 6,
            derived: { hp_max: 12 },
            isPlayer: true,
          },
          {
            id: 'char-2',
            name: 'Bloodied Mage',
            char_class: 'Wizard',
            hp_current: 2,
            hp_max: 10,
          },
          {
            name: 'Unassigned Ally',
            char_class: 'Cleric',
            hp_current: 4,
            derived: { hp_max: 8 },
          },
        ]}
        onOpenCharacter={onOpenCharacter}
      />,
    )

    const party = screen.getByRole('list', { name: '冒险队伍状态' })
    expect(party).toHaveClass('party-hud')
    expect(within(party).getAllByRole('listitem')).toHaveLength(3)

    const current = within(party).getByRole('button', {
      name: 'Tired Hero 当前角色，Tired Hero HP 6/6',
    })
    const currentItem = current.closest('.party-slot-item')
    expect(current).toHaveClass('party-slot-action')
    expect(current).toHaveAttribute('aria-current', 'true')
    expect(current).toHaveAttribute('title', 'Tired Hero HP 6/6')
    expect(within(current).getByText('Tired Hero HP 6/6')).toHaveClass('party-slot-hp-label')
    expect(currentItem.querySelector('.party-slot')).toHaveClass('active')
    expect(currentItem.querySelector('.party-slot-avatar')).toBeInTheDocument()
    expect(currentItem.querySelector('[data-crest="fighter"]')).toBeInTheDocument()

    const bloodied = within(party).getByRole('button', {
      name: 'Bloodied Mage，Bloodied Mage HP 2/10',
    })
    const bloodiedItem = bloodied.closest('.party-slot-item')
    expect(bloodiedItem.querySelector('.party-slot')).toHaveClass('low')
    expect(bloodiedItem.querySelector('.avatar-crack')).toBeInTheDocument()
    expect(bloodiedItem.querySelector('[data-crest="wizard"]')).toHaveAttribute('data-wounded', 'true')
    const bloodiedHpFill = bloodiedItem.querySelector('.party-slot-hp-fill')
    expect(bloodiedHpFill).toBeInTheDocument()
    expect(bloodiedHpFill).toHaveStyle({ '--party-slot-hp-width': '20%' })

    const unassigned = within(party).getByRole('button', {
      name: 'Unassigned Ally，Unassigned Ally HP 4/8',
    })
    expect(unassigned).toBeDisabled()

    fireEvent.click(current)
    fireEvent.click(bloodied)
    fireEvent.click(unassigned)

    expect(onOpenCharacter).toHaveBeenCalledTimes(2)
    expect(onOpenCharacter).toHaveBeenNthCalledWith(1, 'char-1')
    expect(onOpenCharacter).toHaveBeenNthCalledWith(2, 'char-2')
  })
})
