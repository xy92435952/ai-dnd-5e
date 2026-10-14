import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createAdventureCommands } from '../adventureCommands'

const command = { session_id: 's1', character_id: 'original-actor', action_text: 'Open the gate', idempotency_key: 'original-key' }
let api, owner, commands
beforeEach(() => {
  sessionStorage.clear()
  owner = 'alice'
  api = { post: vi.fn(), get: vi.fn() }
  commands = createAdventureCommands(api, { userId: () => owner })
})
const loseResponse = async () => {
  api.post.mockRejectedValueOnce(new Error('response lost'))
  await expect(commands.run(command)).rejects.toThrow('response lost')
}

describe('adventure command delivery recovery', () => {
  it('retains a rejected action draft across reload without blocking a new action', async () => {
    api.post.mockRejectedValueOnce(Object.assign(new Error('rejected'), { status: 400 }))
    await expect(commands.run(command)).rejects.toThrow('rejected')
    commands = createAdventureCommands(api, { userId: () => owner })
    expect(commands.pending('s1')).toBeNull()
    expect(commands.draft('s1')).toBe(command.action_text)
    api.post.mockResolvedValueOnce({ narrative: 'accepted' })
    await commands.run({ ...command, action_text: 'Wait here', idempotency_key: 'new-key' })
    expect(commands.draft('s1')).toBeNull()
  })
  it.each(['pending', 'not_found', 'unknown'])('automatic inspection only reads a %s receipt', async status => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status })
    expect(await commands.inspect('s1')).toMatchObject({ status, command })
    expect(api.post).toHaveBeenCalledTimes(1)
    expect(commands.pending('s1')).not.toBeNull()
  })
  it('automatic inspection restores committed narration without replay and clears the stale draft', async () => {
    await loseResponse()
    const session = { session_revision: 9, logs: [{ role: 'dm', content: 'Gate opened' }] }
    api.get.mockResolvedValueOnce({ status: 'completed' }).mockResolvedValueOnce(session)
    expect(await commands.inspect('s1')).toMatchObject({ status: 'completed', session })
    expect(commands.pending('s1')).toBeNull()
    expect(commands.draft('s1')).toBeNull()
    expect(api.post).toHaveBeenCalledTimes(1)
  })
  it('keeps confirmation when a completed receipt cannot yet load its snapshot', async () => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status: 'completed' }).mockRejectedValueOnce(new Error('offline'))
    await expect(commands.inspect('s1')).rejects.toThrow('offline')
    expect(commands.pending('s1')).not.toBeNull()
  })
  it('creates a stable request key even for a caller that omitted one', async () => {
    api.post.mockRejectedValueOnce(new Error('offline'))
    await expect(commands.run({ ...command, idempotency_key: undefined })).rejects.toThrow('offline')
    const stored = JSON.parse(commands.pending('s1'))
    expect(stored.idempotency_key).toBeTruthy()
    expect(api.post).toHaveBeenLastCalledWith('/game/action', stored)
  })
  it('remounts with the original intent and only reads current state for a completed request', async () => {
    await loseResponse()
    commands = createAdventureCommands(api, { userId: () => owner })
    api.get.mockResolvedValueOnce({ status: 'completed' }).mockResolvedValueOnce({ session_revision: 9 })
    const recovered = await commands.recover('s1')
    expect(api.post).toHaveBeenCalledTimes(1)
    expect(recovered.session.session_revision).toBe(9)
    expect(commands.pending('s1')).toBeNull()
  })
  it('retries an unrecorded request using the identical actor and key', async () => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status: 'not_found' }).mockResolvedValueOnce({ session_revision: 2 })
    api.post.mockResolvedValueOnce({ narrative: 'Gate opened' })
    await commands.recover('s1')
    expect(api.post).toHaveBeenLastCalledWith('/game/action', command)
    expect(commands.pending('s1')).toBeNull()
  })
  it('keeps a running request and blocks a new action', async () => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status: 'pending' })
    await expect(commands.recover('s1')).rejects.toThrow('仍在处理')
    await expect(commands.run({ ...command, action_text: 'Walk away' })).rejects.toThrow('先确认')
    expect(api.post).toHaveBeenCalledTimes(1)
  })
  it('does not replay an expired unknown request; acknowledgment only reads state', async () => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status: 'unknown' }).mockResolvedValueOnce({ session_revision: 3 })
    expect((await commands.recover('s1')).status).toBe('unknown')
    expect(commands.pending('s1')).not.toBeNull()
    api.get.mockResolvedValueOnce({ status: 'unknown' }).mockResolvedValueOnce({ session_revision: 3 })
    await commands.acknowledgeUnknown('s1')
    expect(api.post).toHaveBeenCalledTimes(1)
    expect(commands.pending('s1')).toBeNull()
  })
  it('retains recovery when the authoritative refresh fails after a completed receipt', async () => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status: 'completed' }).mockRejectedValueOnce(new Error('offline'))
    await expect(commands.recover('s1')).rejects.toThrow('offline')
    expect(commands.pending('s1')).not.toBeNull()
  })
  it('clears a known retryable no-commit response and reports the original draft', async () => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status: 'not_found' }).mockResolvedValueOnce({ session_revision: 0 })
    api.post.mockResolvedValueOnce({ retryable: true })
    expect(await commands.recover('s1')).toMatchObject({ status: 'not_committed', command })
    expect(commands.pending('s1')).toBeNull()
  })
  it('partitions pending requests by signed-in user and session', async () => {
    await loseResponse()
    owner = 'bob'
    expect(commands.pending('s1')).toBeNull()
    owner = 'alice'
    expect(commands.pending('s2')).toBeNull()
    expect(JSON.parse(commands.pending('s1'))).toEqual(command)
  })
  it('refetches after receipt confirmation so an earlier snapshot cannot erase committed effects', async () => {
    await loseResponse()
    api.get.mockResolvedValueOnce({ status: 'completed' }).mockResolvedValueOnce({ session_revision: 7 })
    expect(await commands.reconcile('s1', { session_revision: 6 })).toEqual({ session_revision: 7 })
    expect(commands.pending('s1')).toBeNull()
  })
})
