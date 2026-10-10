import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, cleanup } from '@testing-library/react'
import ModuleArtStudio from '../ModuleArtStudio'
import { moduleArtApi } from '../../api/moduleArt'

vi.mock('../../api/moduleArt', () => ({ moduleArtApi: {
  get: vi.fn(), start: vi.fn(), retry: vi.fn(), cancel: vi.fn(), image: vi.fn(),
} }))

beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); moduleArtApi.image.mockResolvedValue(new Blob(['webp']))
  URL.createObjectURL = vi.fn(() => 'blob:preview'); URL.revokeObjectURL = vi.fn() })
afterEach(cleanup)

it('starts a bounded generation job and displays background progress without closing the library', async () => {
  let result = { status: 'none', assets: [] }
  moduleArtApi.get.mockImplementation(async () => result)
  moduleArtApi.start.mockImplementation(async () => {
    result = { status: 'active', assets: [{ id: 'a', kind: 'scene', name: '雾港', status: 'generating', attempts: 1 }] }
    return { status: 'waiting' }
  })
  const onClose = vi.fn()
  render(<ModuleArtStudio module={{ id: 'm', name: '海港冒险', parse_status: 'done' }} capabilities={{ enabled: true, max_images: 6 }} onClose={onClose} />)
  fireEvent.change(await screen.findByRole('combobox'), { target: { value: '2' } })
  fireEvent.click(screen.getByRole('button', { name: '生成模组配图' }))
  await waitFor(() => expect(moduleArtApi.start).toHaveBeenCalledWith('m', 2))
  expect(await screen.findByText('✧ 正在绘制…')).toBeTruthy()
  expect(onClose).not.toHaveBeenCalled()
})

it('retries only the selected failed picture and retains the successful image', async () => {
  const assets = [{ id: 'ok', kind: 'npc', name: '船长', status: 'ready', attempts: 1 },
    { id: 'bad', kind: 'scene', name: '灯塔', status: 'failed', attempts: 1, error: '连接失败' }]
  moduleArtApi.get.mockResolvedValue({ status: 'partial', assets })
  render(<ModuleArtStudio module={{ id: 'm', name: '海港冒险', parse_status: 'done' }} capabilities={{ enabled: true, max_images: 6 }} onClose={() => {}} />)
  expect(await screen.findByAltText('船长')).toHaveAttribute('src', 'blob:preview')
  fireEvent.click(screen.getByRole('button', { name: '重试这张图片' }))
  await waitFor(() => expect(moduleArtApi.retry).toHaveBeenCalledWith('bad'))
  expect(moduleArtApi.start).not.toHaveBeenCalled()
})

it('reports a failed load rather than leaving an endless loading state', async () => {
  moduleArtApi.get.mockRejectedValue(new Error('读取失败'))
  render(<ModuleArtStudio module={{ id: 'm', name: '海港冒险' }} onClose={() => {}} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('读取失败')
  expect(screen.queryByText('正在读取资产…')).toBeNull()
})
