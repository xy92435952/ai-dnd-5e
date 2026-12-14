import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { useTableDice } from '../../../hooks/useTableDice'
import { useGameStore } from '../../../store/gameStore'
import { gameApi } from '../../../api/client'
import MultiplayerDiceCeremony from '../MultiplayerDiceCeremony'
import DialoguePendingCheck from '../DialoguePendingCheck'
import DiceRollerOverlay from '../../DiceRollerOverlay'
import { animateServerDice } from '../../../utils/diceRoller'
import { playTableDice } from '../../../utils/tableDicePhysics'

vi.mock('../../../api/client', () => ({ gameApi: { helpCheck: vi.fn(), reactToCheck: vi.fn() } }))
vi.mock('../../../utils/diceRoller', () => ({ clearDiceBox: vi.fn(), animateServerDice: vi.fn() }))

const pending = {
  check_id: 'lock', actor_user_id: 'actor', actor_character_id: 'ada', actor_name: '艾达',
  check_type: '调查', context: '细看锁芯', dc: 16, phase: 'pending', reactions: [],
}
const help = { helper_character_name: '罗恩', reason: '帮忙挡风', applied_effect: 'granted_advantage' }
const roll = { ...pending, phase: 'resolved', type: 'dice_roll_ceremony', d20: 17, other_roll: 3,
  modifier: 4, total: 21, success: true, advantage: true, help_assist: help }
const props = { sessionId: 's', myUserId: 'b', character: { id: 'ron', hp_current: 8 },
  check: pending, onUpdate: vi.fn() }
const initialShow = useGameStore.getState().showDice

afterEach(() => {
  vi.clearAllMocks()
  useGameStore.setState({ diceRoll: null, showDice: initialShow })
})

describe('同桌检定', () => {
  it('provides three inspirations, trims roleplay and never lets a spectator roll', async () => {
    gameApi.helpCheck.mockResolvedValue({ ...pending, help_assist: help })
    const { container } = render(<MultiplayerDiceCeremony {...props} />)
    expect(screen.getByText(/艾达.*调查.*16/)).toBeVisible()
    expect(screen.queryByText(/投掷 d20/)).toBeNull()
    const submit = screen.getByRole('button', { name: /上前协助/ })
    expect(submit).toBeDisabled()
    const ideas = container.querySelectorAll('.table-ideas button')
    expect(ideas).toHaveLength(3)
    fireEvent.click(ideas[1])
    expect(submit).toBeEnabled()
    fireEvent.change(screen.getByLabelText('协助理由'), { target: { value: '  帮忙挡风  ' } })
    fireEvent.click(submit)
    expect(gameApi.helpCheck).toHaveBeenCalledWith('s', 'lock', 'ron', '帮忙挡风')
    await waitFor(() => expect(props.onUpdate).toHaveBeenCalledWith(expect.objectContaining({ help_assist: help })))
  })

  it.each([{ conditions: ['stunned'] }, { hp_current: 0 }, { presence: { present: false } }])(
    'blocks an absent or incapacitated helper %o', partial => {
      render(<MultiplayerDiceCeremony {...props} character={{ ...props.character, ...partial }} />)
      expect(screen.getByRole('button', { name: /上前协助/ })).toBeDisabled()
    })

  it('reserves the pending control for the actor and shows the canceled disadvantage banner', () => {
    const { rerender } = render(<MultiplayerDiceCeremony {...props} myUserId="actor" />)
    expect(screen.queryByLabelText('同桌检定')).toBeNull()
    const check = { ...pending, help_assist: { ...help, applied_effect: 'canceled_disadvantage' } }
    rerender(<MultiplayerDiceCeremony {...props} check={check} />)
    expect(screen.getByRole('button', { name: /上前协助/ })).toBeDisabled()
    rerender(<DialoguePendingCheck pendingCheck={check} />)
    expect(screen.getByText(/罗恩 已上前协助/)).toHaveTextContent('已抵消劣势')
    expect(screen.getByText(/投掷 d20/)).toBeEnabled()
  })

  it('plays exactly once for an HTTP/WS race and ignores stale reaction lists and stale help', () => {
    const show = vi.fn()
    useGameStore.setState({ showDice: show })
    const { result } = renderHook(() => useTableDice('s', 'actor'))
    act(() => {
      result.current.receive(roll)
      result.current.receive({ ...roll, result: roll })
      result.current.receive({ ...pending, help_assist: help })
      for (const version of [2, 1]) result.current.receive({ type: 'dice_reaction_updated', check_id: 'lock',
        reaction_version: version, reactions: [{ user_id: 'b', emote: version === 2 ? 'gasp' : 'skull' }] })
      result.current.receive({ type: 'dice_reaction_updated', check_id: 'old', reaction_version: 3, reactions: [] })
    })
    expect(show).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      result: 17, otherRoll: 3, count: 2, source: 'server', label: '🎲 艾达 · 调查检定 (DC 16)', helperName: '罗恩',
    }))
    expect(result.current.ceremony.phase).toBe('resolved')
    expect(result.current.ceremony.reactions[0].emote).toBe('gasp')
  })

  it('restores reactions without replaying the animation and allows switching', async () => {
    const show = vi.fn()
    useGameStore.setState({ showDice: show })
    const { result } = renderHook(() => useTableDice('s', 'b'))
    const saved = { ...pending, phase: 'resolved', result: roll, reaction_version: 1,
      reactions: [{ user_id: 'b', display_name: '罗恩', emote: 'skull' }] }
    act(() => result.current.restore(saved))
    expect(show).not.toHaveBeenCalled()
    gameApi.reactToCheck.mockResolvedValue({ ...saved, reaction_version: 2, reactions: [] })
    render(<MultiplayerDiceCeremony {...props} check={result.current.ceremony} />)
    expect(screen.getByText('罗恩 💀')).toBeVisible()
    expect(screen.getByRole('button', { name: /完蛋/ })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('button', { name: /漂亮/ }))
    expect(gameApi.reactToCheck).toHaveBeenCalledWith('s', 'lock', 'applause')
    await waitFor(() => expect(props.onUpdate).toHaveBeenCalledOnce())
  })

  it('does not close or throw again when reacting in the original overlay', async () => {
    gameApi.reactToCheck.mockResolvedValue({ ...roll, reaction_version: 1 })
    const stop = vi.fn()
    animateServerDice.mockReturnValue(stop)
    const { result } = renderHook(() => useTableDice('s', 'b'))
    render(<DiceRollerOverlay {...props} check={roll} />)
    act(() => result.current.receive(roll))
    expect(await screen.findByText(/罗恩 协助/)).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: /天命/ }))
    await waitFor(() => expect(props.onUpdate).toHaveBeenCalledOnce())
    expect(screen.getByText('17')).toBeVisible()
    expect(animateServerDice).toHaveBeenCalledOnce()
    fireEvent.click(screen.getByText(/任意处关闭/))
    expect(stop).toHaveBeenCalledOnce()
  })

  it('aligns only its own original d20 mesh and releases the temporary settlement hook', async () => {
    const set = vi.fn()
    class World { handleAsleep() { return 'asleep' } }
    const original = World.prototype.handleAsleep
    const world = new World()
    const box = { canvas: { style: {} }, roll: ([item]) => {
      const die = { mesh: { rotationQuaternion: { set } }, config: { meshName: 'base' },
        scene: { themeData: { base: { colliderFaceMap: { d20: { 0: 17 } } } },
          getMeshByName: () => ({ getIndices: () => [0, 1, 2], getVerticesData: () => [0, 1, 0, 1, 1, 0, -1, 1, 0] }) } }
      world.handleAsleep(die)
      expect(set).not.toHaveBeenCalled()
      die.config.data = item.data
      return world.handleAsleep(die)
    } }
    expect(await playTableDice(box, World, [17]).completion).toBe('asleep')
    expect(set).toHaveBeenCalledOnce()
    expect(World.prototype.handleAsleep).toBe(original)
  })
})
