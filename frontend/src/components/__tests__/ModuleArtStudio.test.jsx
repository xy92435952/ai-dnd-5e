import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, cleanup, act } from '@testing-library/react'
import ModuleArtStudio from '../ModuleArtStudio'
import { moduleArtApi } from '../../api/moduleArt'

vi.mock('../../api/moduleArt', () => ({ moduleArtApi: {
  editBrief: vi.fn(), get: vi.fn(), start: vi.fn(), retry: vi.fn(), resume: vi.fn(), cancel: vi.fn(), image: vi.fn(),
} }))

beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); moduleArtApi.image.mockResolvedValue(new Blob(['webp']))
  URL.createObjectURL = vi.fn(() => 'blob:preview'); URL.revokeObjectURL = vi.fn() })
afterEach(() => { cleanup(); vi.useRealTimers() })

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

it('unlimited studio resumes missing art, filters categories and opens a full preview', async () => {
  const assets = [{ id: 'ok', kind: 'npc', name: '船长', status: 'ready', attempts: 1 },
    { id: 'later', kind: 'scene', name: '灯塔', status: 'deferred', attempts: 0 },
    { id: 'bad', kind: 'monster', name: '巨蛛', status: 'failed', attempts: 5 }]
  moduleArtApi.get.mockResolvedValue({ status: 'partial', assets })
  render(<ModuleArtStudio module={{ id: 'm', name: '海港冒险', parse_status: 'done' }} capabilities={{ enabled: true, unlimited: true }} onClose={() => {}} />)
  expect(await screen.findByRole('progressbar')).toHaveAttribute('value', '1')
  fireEvent.click(screen.getByRole('button', { name: '补全剩余 2 项配图' }))
  await waitFor(() => expect(moduleArtApi.resume).toHaveBeenCalledWith('m'))
  fireEvent.click(screen.getByRole('button', { name: '重试这张图片' }))
  await waitFor(() => expect(moduleArtApi.retry).toHaveBeenCalledWith('bad'))
  fireEvent.click(screen.getByRole('button', { name: '人物 1' }))
  expect(screen.queryByText('灯塔')).toBeNull()
  fireEvent.click(await screen.findByRole('button', { name: '查看船长大图' }))
  expect(screen.getByRole('dialog', { name: '船长大图' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '返回工坊' }))
  expect(screen.queryByRole('dialog', { name: '船长大图' })).toBeNull()
})

it('unlimited generation does not present a quantity picker', async () => {
  moduleArtApi.get.mockResolvedValue({ status: 'none', assets: [] })
  render(<ModuleArtStudio module={{ id: 'm', name: '海港冒险', parse_status: 'done' }} capabilities={{ enabled: true, unlimited: true }} onClose={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '生成模组配图' }))
  await waitFor(() => expect(moduleArtApi.start).toHaveBeenCalledWith('m', undefined))
  expect(screen.queryByRole('combobox')).toBeNull()
})

it('resumes status reads after a network failure without generating anything twice', async () => {
  vi.useFakeTimers()
  moduleArtApi.get.mockRejectedValueOnce(new TypeError('连接中断')).mockResolvedValue({ status: 'complete', assets: [] })
  await act(async () => { render(<ModuleArtStudio module={{ id: 'm', name: '冒险' }} onClose={() => {}} />) })
  expect(screen.getByRole('alert')).toHaveTextContent('连接中断')
  await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.getByRole('status')).toHaveTextContent('0 / 0')
  expect(moduleArtApi.start).not.toHaveBeenCalled()
})

it('edits a failed image brief without starting generation or replacing ready art', async () => {
  moduleArtApi.get.mockResolvedValue({ status: 'partial', assets: [
    { id: 'bad', kind: 'scene', name: '灯塔', status: 'failed', art_brief: '旧描述', brief_revision: 'rev1' },
    { id: 'ready', kind: 'npc', name: '船长', status: 'ready' },
  ], preflight: { playable: true, art_ready: 1, art_total: 2, issues: [], scope: '配图不阻止开局' } })
  render(<ModuleArtStudio module={{ id: 'm', name: '海港冒险' }} capabilities={{ enabled: true }} onClose={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '修改配图描述' }))
  fireEvent.change(screen.getByLabelText('公开外观'), { target: { value: '石砌灯塔，雨后的海岸' } })
  fireEvent.click(screen.getByRole('button', { name: '保存描述' }))
  await waitFor(() => expect(moduleArtApi.editBrief).toHaveBeenCalledWith('bad', '石砌灯塔，雨后的海岸', 'rev1'))
  expect(moduleArtApi.start).not.toHaveBeenCalled()
  expect(moduleArtApi.retry).not.toHaveBeenCalled()
})
