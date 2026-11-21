import { act, cleanup, render, renderHook, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
vi.mock('../../../api/client', () => ({ gameApi: { move: vi.fn() }, roomsApi: {} }))
import { gameApi } from '../../../api/client'
import { useCombatPageActions } from '../../../hooks/useCombatPageActions'
import { applyActionResultEntityStates } from '../../../utils/combat'
import CombatLogEntry from '../CombatLogEntry'
import magic from './fixtures/blight-151/magical-plant-response.json'
import magicSession from './fixtures/blight-151/magical-plant-session-get.json'
import reaction from './fixtures/blight-151/ready-wither-reaction-response.json'
import move from './fixtures/blight-151/ready-wither-move-response.json'
import readySession from './fixtures/blight-151/ready-wither-session-get.json'

afterEach(() => { cleanup(); vi.clearAllMocks(); sessionStorage.clear() })

it('renders the complete actual magical-plant response and persisted log and applies its authoritative unique HP', () => {
  const live = { role: magic.log_role, content: magic.narration, dice_result: magic.dice_result }
  const saved = magicSession.logs.find(log => log.dice_result?.dice?.object_results?.some(row => row.effect === 'damage'))
  expect(saved).toBeTruthy()
  const view = render(<CombatLogEntry log={live} />)
  for (const log of [live, saved]) {
    view.rerender(<CombatLogEntry log={log} />)
    const section = screen.getByLabelText('战报骰子')
    expect(section).toHaveTextContent('C151 Enchanted Orchid')
    expect(section).toHaveTextContent('体质豁免 20 / DC 16：成功')
    expect(section).toHaveTextContent('坏死伤害 16；剩余 HP 84/100')
    expect(section).not.toHaveTextContent(/8d8|法术攻击|已枯死/)
  }
  const target = magic.target_state
  const before = { entities: {}, plants: [{ id: target.target_id, hp_current: target.hp_before }] }
  expect(applyActionResultEntityStates(before, magic).plants[0].hp_current).toBe(84)
  expect(before.plants[0].hp_current).toBe(100)
})

it('routes the complete actual Ready move through the real page hook and shows withering consistently with session GET', async () => {
  gameApi.move.mockResolvedValueOnce(move)
  const entities = Object.fromEntries([readySession.player, ...readySession.companions].map(actor => [actor.id, actor]))
  const combat = { ...reaction.combat, entities }
  const addLog = vi.fn(), setError = vi.fn(), noop = () => {}
  const hook = renderHook(() => useCombatPageActions({ sessionId: reaction.combat.session_id,
    playerId: move.entity_id, combat, entities, entityPositions: combat.entity_positions,
    playerPos: move.movement.from, moveMode: true, canActThisTurn: true, isProcessing: false,
    setError, setCombat: noop, setTurnState: noop, setClassResources: noop, setReactionPrompt: noop,
    setMoveMode: noop, setCombatOver: noop, setIsProcessing: noop, addLog, onLoadCombat: async () => ({ combat }) }))
  await act(async () => hook.result.current.handleMoveTo(move.x, move.y))
  expect(setError.mock.calls.map(([message]) => message).filter(Boolean)).toEqual([])
  expect(gameApi.move).toHaveBeenCalledOnce()
  const live = addLog.mock.calls.map(([log]) => log).find(log => log.dice_result?.type === 'ready_action')
  const saved = readySession.logs.find(log => log.dice_result?.type === 'ready_action')
  expect(live).toBeTruthy()
  expect(saved).toBeTruthy()
  const view = render(<CombatLogEntry log={live} />)
  for (const log of [live, saved]) {
    view.rerender(<CombatLogEntry log={log} />)
    expect(screen.getByLabelText('战报效果')).toHaveTextContent('植物 C151 Living Shrub：已枯死')
    expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
    expect(screen.getByLabelText('战报效果')).not.toHaveTextContent(/伤害 0|HP|豁免|8d8/)
  }
})
