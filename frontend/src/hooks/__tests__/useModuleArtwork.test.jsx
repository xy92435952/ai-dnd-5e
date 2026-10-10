import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor, cleanup } from '@testing-library/react'
import { useModuleArtUrl, useSessionArtwork } from '../useModuleArtwork'
import { moduleArtApi } from '../../api/moduleArt'

vi.mock('../../api/moduleArt', () => ({ moduleArtApi: { session: vi.fn(), image: vi.fn() } }))
beforeEach(() => { vi.clearAllMocks(); localStorage.clear()
  URL.createObjectURL = vi.fn(() => 'blob:art'); URL.revokeObjectURL = vi.fn() })
afterEach(cleanup)

it('rejects a late scene response and immediately hides art when the revision changes', async () => {
  let resolveOld
  moduleArtApi.session.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    .mockResolvedValue({ scene: { location: '新地点' }, portraits: {}, pending: false })
  const { result, rerender } = renderHook(({ revision }) => useSessionArtwork('s', revision, 'place', 0), { initialProps: { revision: 1 } })
  rerender({ revision: 2 })
  await waitFor(() => expect(result.current?.scene.location).toBe('新地点'))
  await act(async () => resolveOld({ scene: { location: '旧地点秘密' }, pending: false }))
  expect(result.current.scene.location).toBe('新地点')
  expect(moduleArtApi.session.mock.calls[0][1].aborted).toBe(true)
})

it('revokes private blob URLs on navigation and never reuses one from a different session', async () => {
  moduleArtApi.image.mockResolvedValue(new Blob(['webp']))
  const { result, rerender, unmount } = renderHook(({ id }) => useModuleArtUrl('asset', id), { initialProps: { id: 's1' } })
  await waitFor(() => expect(result.current).toBe('blob:art'))
  let resolveNext
  moduleArtApi.image.mockImplementationOnce(() => new Promise(resolve => { resolveNext = resolve }))
  rerender({ id: 's2' })
  expect(result.current).toBeNull()
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:art')
  unmount()
  await act(async () => resolveNext(new Blob(['webp'])))
  expect(URL.createObjectURL).toHaveBeenCalledTimes(1)
})
