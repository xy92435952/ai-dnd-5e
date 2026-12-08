import { afterEach, expect, it, vi } from 'vitest'
import { createAdventureActionStream } from '../adventureActionStream'

afterEach(() => vi.unstubAllGlobals())

const transport = () => createAdventureActionStream({ token: () => 'test-token', onUnauthorized: vi.fn() })

it('uses the same Bearer command and decodes NDJSON across byte boundaries', async () => {
  const lines = [
    { type: 'stage_cue', cue_text: '门前' },
    { type: 'narrative_beat', beat_index: 0, narrative_so_far: '门开了。' },
    { type: 'final', response: { narrative: '门开了。' } },
  ]
  const bytes = new TextEncoder().encode(lines.map(value => JSON.stringify(value)).join('\n') + '\n')
  const body = new ReadableStream({ start(controller) {
    for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
    controller.close()
  } })
  const fetch = vi.fn().mockResolvedValue(new Response(body, { headers: { 'Content-Type': 'application/x-ndjson' } }))
  vi.stubGlobal('fetch', fetch)
  const command = { session_id: 's', idempotency_key: 'same', action_text: 'Inspect' }
  const onStageCue = vi.fn(), onNarrativeBeat = vi.fn()
  expect(await transport()(command, { onStageCue, onNarrativeBeat })).toEqual(lines[2].response)
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/game/action/stream',
    expect.objectContaining({ method: 'POST', body: JSON.stringify(command),
      headers: expect.objectContaining({ Authorization: 'Bearer test-token' }) }))
  expect(onStageCue).toHaveBeenCalledExactlyOnceWith(lines[0])
  expect(onNarrativeBeat).toHaveBeenCalledExactlyOnceWith(lines[1])
})

it('falls back only when the endpoint is unavailable and preserves a real preflight status', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ detail: 'Not Found' }, { status: 404 }))
    .mockResolvedValueOnce(Response.json({ detail: 'Session not found' }, { status: 404 }))
    .mockResolvedValueOnce(Response.json({ detail: 'Pending check' }, { status: 409 }))
  vi.stubGlobal('fetch', fetch)
  const request = transport()
  expect(await request({}, {})).toBeNull()
  await expect(request({}, {})).rejects.toMatchObject({ status: 404, message: 'Session not found' })
  await expect(request({}, {})).rejects.toMatchObject({ status: 409 })
})

it('treats a stream with no final result as an uncertain delivery', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{"type":"stage_cue"}\n',
    { headers: { 'Content-Type': 'application/x-ndjson' } })))
  await expect(transport()({}, {})).rejects.toThrow('行动流已中断')
})
