import { act, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { collectSpellCastTargetIds, getSpellCastDisabledReason } from '../../../utils/combat'
import { buildSpellCastPlan } from '../../../utils/spellCastPlan'
import { buildSpellRuleBadges, buildSpellRulePreview } from '../../../utils/spellRuleBadges'
import SpellModal from '../SpellModal'
import ReadySpellControl from '../ReadySpellControl'

const { spellRoll, spellConfirm } = vi.hoisted(() => ({ spellRoll: vi.fn(), spellConfirm: vi.fn() }))
vi.mock('../../../api/client', () => ({ gameApi: { spellRoll, spellConfirm } }))
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'

// The admitted backend/data/spells_srd.json record has numeric range 0 and no
// target hint. Keep its retaliation wording: it previously became an attack badge.
const spell = { name: '寒甲', name_en: 'Armor of Agathys', type: 'utility', level: 1,
  school: '防护', casting_time: 'action', range: 0, concentration: false, save: null,
  desc: '获得5点临时HP；当有临时HP时，击中你的近战攻击者受5点寒冷伤害。升环：每高一环多5点临时HP和伤害。',
  classes: ['Warlock'] }
const combat = { combat_id: 'battle', round_number: 1, current_turn_index: 0,
  turn_order: [{ character_id: 'mage' }], turn_states: {},
  entities: { mage: { id: 'mage', name: '法师', hp_current: 20 },
    foe: { id: 'foe', name: '守卫', hp_current: 20, is_enemy: true },
    absent: { id: 'absent', name: '离场者', hp_current: 20, conditions: ['banished'] } } }

beforeEach(() => {
  sessionStorage.clear()
  vi.resetAllMocks()
  spellRoll.mockResolvedValue({ pending_spell_id: 'cast', spell_name: spell.name })
  spellConfirm.mockResolvedValue({ action: 'reaction_prompt', reaction_prompt: {
    trigger: 'temporary_hp_choice', pending_reaction_id: 'grant', reactor_character_id: 'mage' } })
})

describe('admitted Armor of Agathys targeting', () => {
  it.each([null, 'foe', 'absent'])('sends only the caster despite selected map target %s', async selectedTarget => {
    expect(spell).toMatchObject({ name: '寒甲', type: 'utility', range: 0, save: null })
    expect(collectSpellCastTargetIds({ spell, playerId: 'mage', selectedTarget, combat })).toEqual(['mage'])
    expect(getSpellCastDisabledReason({ spell, level: 1, playerId: 'mage', selectedTarget, combat,
      available: () => 2 })).toBe('')
    const setters = Object.fromEntries(['setIsProcessing', 'setSpellModalOpen', 'setError', 'setTurnState',
      'setCombat', 'setPlayerSpellSlots', 'setClassResources', 'addLog', 'setSelectedTarget', 'setCombatOver',
      'showDice', 'loadCombatSnapshot'].map(name => [name, vi.fn()]))
    const hook = renderHook(() => useCombatSpellFlow({ sessionId: 'session', playerId: 'mage', selectedTarget,
      combat, processingRef: { current: false }, playerSpellSlots: { '1st': 2 }, ...setters }))
    await act(() => hook.result.current.handleCastSpell(spell, 1))
    expect(spellRoll).toHaveBeenCalledWith('session', expect.objectContaining({
      caster_id: 'mage', target_id: 'mage', target_ids: ['mage'], spell_name: '寒甲', spell_level: 1 }))
    expect(spellConfirm).toHaveBeenCalledWith('session', 'cast', {})
    expect(hook.result.current.spellWaiting).toBe(true)
    expect(setters.showDice).not.toHaveBeenCalled()
  })

  it('does not infer self targeting for other range-zero utility spells or similar names', () => {
    for (const name of ['Other Ward', 'Armor of Agathys Improved']) {
      expect(collectSpellCastTargetIds({ spell: { name, type: 'utility', range: 0 },
        playerId: 'mage', combat })).toEqual([])
    }
  })

  it('does not mistake retaliating against a melee attacker for a spell attack', () => {
    expect(buildSpellRuleBadges(spell)).toContainEqual({ key: 'target', label: '自身' })
    expect(buildSpellRuleBadges(spell).some(badge => badge.key === 'attack')).toBe(false)
    expect(buildSpellRulePreview(spell)).toContainEqual({ key: 'resolve', label: '结算', value: '作用于自身，无需攻击或豁免' })
    const plan = buildSpellCastPlan({ spell, level: 1, slots: { '1st': 2 }, selectedTarget: 'foe',
      playerId: 'mage', combat })
    expect(plan.rows.find(row => row.label === '目标').value).toBe('自身（法师）')
    expect(plan.rows.find(row => row.label === '效果').value).toContain('临时生命')
    expect(plan.rows.find(row => row.label === '判定').value).toBe('无需攻击或豁免')
  })

  it.each([null, 'foe'])('shows a self-only cast and a separate Ready trigger for selection %s', selectedTarget => {
    const onCast = vi.fn(), onReady = vi.fn()
    render(<SpellModal spells={[spell]} quickPick={spell.name} slots={{ '1st': 2 }} playerId="mage"
      combat={combat} selectedTarget={selectedTarget} onCast={onCast} onReady={onReady} onClose={vi.fn()} />)
    expect(screen.getByRole('button', { name: '施放【寒甲】' })).toBeEnabled()
    const plan = screen.getByRole('region', { name: '施法计划' })
    expect(within(plan).getAllByText('自身（法师）')).toHaveLength(2)
    expect(within(plan).queryByText(/需要选择目标|法术攻击/)).not.toBeInTheDocument()
    expect(screen.getByRole('list', { name: '法术规则 寒甲' })).not.toHaveTextContent('法术攻击')
    expect(screen.getByRole('list', { name: '目标适配 寒甲' })).toHaveTextContent('自身')
    expect(screen.getByRole('list', { name: '目标适配 寒甲' })).not.toHaveTextContent(/选目标|守卫/)
    fireEvent.click(screen.getByRole('button', { name: '施放【寒甲】' }))
    expect(onCast).toHaveBeenCalledWith(spell, 1)
    const ready = screen.getByRole('button', { name: '准备【寒甲】' })
    if (selectedTarget) {
      expect(ready).toBeEnabled()
      expect(screen.getByText(/移动生物只是触发目标/)).toHaveTextContent('只为你自己提供临时生命')
      fireEvent.click(ready)
      expect(onReady).toHaveBeenCalledWith(spell, 1, 'foe')
    } else expect(ready).toBeDisabled()
  })

  it('permits the admitted self grant with an explicit self range but still needs another mover', () => {
    const selfSpell = { ...spell, range: 'Self' }, onReady = vi.fn()
    const view = render(<ReadySpellControl spell={selfSpell} level={1} slots={{ '1st': 2 }}
      playerId="mage" targetId="foe" combat={combat} onReady={onReady} />)
    const button = screen.getByRole('button', { name: '准备【寒甲】' })
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(onReady).toHaveBeenCalledWith(selfSpell, 1, 'foe')
    view.rerender(<ReadySpellControl spell={selfSpell} level={1} slots={{ '1st': 2 }}
      playerId="mage" targetId="mage" combat={combat} onReady={onReady} />)
    expect(button).toBeDisabled()
  })
})
