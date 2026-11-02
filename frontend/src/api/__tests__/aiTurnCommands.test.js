import { beforeEach, expect, it, vi } from 'vitest'
import { createAiTurnCommands } from '../aiTurnCommands'

const body = { combat_id: 'old-battle', expected_turn_token: '2:0:enemy' }
const key = 'ai-turn-command:u:s'
const failure = status => Object.assign(new Error('lost response'), status ? { status } : {})
beforeEach(() => sessionStorage.clear())

it.each([undefined, 408, 429, 503])('keeps an uncertain POST (%s) and recovers the exact turn after reload', async status => {
  const commands = createAiTurnCommands(), refresh = vi.fn(async () => ({ combat: null }))
  const send = vi.fn().mockRejectedValueOnce(failure(status)).mockResolvedValue({ combat_over: true })
  await expect(commands.run('s', 'u', body, send, refresh)).rejects.toThrow('lost')
  expect(JSON.parse(commands.pending('s', 'u'))).toEqual(body)
  expect(refresh).not.toHaveBeenCalled()
  expect(commands.pending('s', 'another')).toBeNull()
  expect(commands.pending('another', 'u')).toBeNull()
  const reloaded = createAiTurnCommands()
  expect((await reloaded.recover('s', 'u', send, refresh)).result.combat_over).toBe(true)
  expect(send.mock.calls.map(([payload]) => payload)).toEqual([body, body])
  expect(reloaded.pending('s', 'u')).toBeNull()
})

it.each([undefined, 403, 404])('retains the original turn when a successful POST is followed by snapshot failure (%s)', async status => {
  const commands = createAiTurnCommands(), send = vi.fn(async () => ({ combat_over: true }))
  await expect(commands.run('s', 'u', body, send, async () => { throw failure(status) })).rejects.toThrow()
  expect(JSON.parse(commands.pending('s', 'u'))).toEqual(body)
  await commands.recover('s', 'u', send, async () => ({ combat: null }))
  expect(send).toHaveBeenCalledTimes(2)
})

it.each([403, 409])('acknowledges rejected recovery only after a fresh snapshot (%s)', async status => {
  sessionStorage.setItem(key, JSON.stringify(body))
  const commands = createAiTurnCommands(), send = vi.fn(async () => { throw failure(status) })
  await expect(commands.recover('s', 'u', send, async () => null)).rejects.toThrow('尚未确认')
  expect(commands.pending('s', 'u')).not.toBeNull()
  const answer = await commands.recover('s', 'u', send, async () => ({ combat: { combat_id: 'new-battle' } }))
  expect(answer.notice).toContain('服务器未重做行动')
  expect(answer.result).toBeUndefined()
  expect(commands.pending('s', 'u')).toBeNull()
})

it('rejects a new automatic turn while an old request is outstanding', async () => {
  const commands = createAiTurnCommands(), send = vi.fn(async () => { throw failure() })
  await expect(commands.run('s', 'u', body, send, vi.fn())).rejects.toThrow()
  await expect(commands.run('s', 'u', { ...body, combat_id: 'new' }, send, vi.fn())).rejects.toThrow('尚未确认')
  expect(send).toHaveBeenCalledTimes(1)
})

it('serializes recovery and keeps a failed storage write in memory', async () => {
  const commands = createAiTurnCommands(() => { throw new Error('storage disabled') })
  let resolve
  const send = vi.fn(() => new Promise(done => { resolve = done }))
  const running = commands.run('s', 'u', body, send, async () => ({ combat: null }))
  expect(JSON.parse(commands.pending('s', 'u'))).toEqual(body)
  await expect(commands.recover('s', 'u', send, vi.fn())).rejects.toThrow('正在确认')
  resolve({ combat_over: true })
  await running
  expect(commands.pending('s', 'u')).toBeNull()
})

it('never sends corrupted local data and does not clear it until synchronization succeeds', async () => {
  sessionStorage.setItem(key, '{broken')
  const commands = createAiTurnCommands(), send = vi.fn()
  await expect(commands.recover('s', 'u', send, async () => null)).rejects.toThrow('无法读取')
  const result = await commands.recover('s', 'u', send, async () => ({ combat: null }))
  expect(result.notice).toContain('没有重新发送')
  expect(send).not.toHaveBeenCalled()
  expect(commands.pending('s', 'u')).toBeNull()
})

it('clears a definitively rejected new command without performing a follow-up snapshot', async () => {
  const commands = createAiTurnCommands(), refresh = vi.fn()
  await expect(commands.run('s', 'u', body, async () => { throw failure(422) }, refresh)).rejects.toThrow()
  expect(commands.pending('s', 'u')).toBeNull()
  expect(refresh).not.toHaveBeenCalled()
})
