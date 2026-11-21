import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import SpellModal from '../SpellModal'
import actual from './fixtures/thunderwave-ready-public-plan.json'

afterEach(cleanup)

it('keeps a real object-only Ready cube usable without labeling it empty or guessing object eligibility', async () => {
  const ready = vi.fn()
  const props = { spells: [actual.spell], quickPick: actual.spell.name, slots: { '1st': 4 },
    combat: actual.combat, playerId: actual.caster_id, selectedTarget: actual.ward_id,
    onCast: vi.fn(), onReady: ready, onClose: vi.fn() }
  const view = render(<SpellModal {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 7,5 · 15 尺' }))
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('未见范围内生物')
  expect(plan).toHaveTextContent('合格物体由服务器结算；施法仍会产生 300 尺内可闻的雷鸣声。')
  expect(plan).not.toHaveTextContent(/空范围|没有可结算目标|重新选择落点/)
  expect(screen.getByRole('button', { name: '重新选择方向点' })).toBeEnabled()
  expect(screen.getByRole('button', { name: '施放【雷鸣波】' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '准备【雷鸣波】' }))
  expect(ready).toHaveBeenCalledWith(actual.spell, 1, actual.ward_id, {
    aoe_direction: '1_0', area_face_offset_ft: 0, area_include_origin: false,
  })
  // Public objects do not expose secured/footprint. Their mere presence must not
  // be turned into a guessed target count or affect this valid empty-cube cast.
  view.rerender(<SpellModal {...props} combat={{ ...actual.combat, objects: [] }} />)
  expect(plan).toHaveTextContent('未见范围内生物')
  expect(screen.getByRole('button', { name: '准备【雷鸣波】' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '重新选择方向点' }))
  expect(plan).not.toHaveTextContent('方向点 7, 5')
})
