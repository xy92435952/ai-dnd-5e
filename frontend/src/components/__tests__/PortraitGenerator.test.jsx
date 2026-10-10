import { useState } from 'react'
import { beforeEach, afterEach, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
import PortraitGenerator from '../PortraitGenerator'
import { portraitGenerationApi } from '../../api/portraitGeneration'
import { moduleArtApi } from '../../api/moduleArt'

vi.mock('../../api/portraitGeneration', () => ({ portraitGenerationApi: { latest: vi.fn(), start: vi.fn(), retry: vi.fn() } }))
vi.mock('../../api/moduleArt', () => ({ moduleArtApi: { capabilities: vi.fn() } }))
vi.mock('../CharacterPortrait', () => ({ default: ({ entity }) => <div data-testid="candidate">{entity.portrait.asset_id}</div> }))
beforeEach(() => { vi.clearAllMocks(); moduleArtApi.capabilities.mockResolvedValue({ enabled: true, daily_limit: 24 }); portraitGenerationApi.latest.mockResolvedValue(null) })
afterEach(cleanup)

function Editor({ onChange = () => {} }) {
  const [value, setValue] = useState({ id: 'hero', name: 'Aria', race: 'Elf', char_class: 'Ranger', gender: 'female', portrait: { source: 'auto' } })
  return <PortraitGenerator value={value} onChange={next => { setValue(next); onChange(next) }} backstory="银白短发，琥珀眼睛，穿绿色旅行斗篷。" />
}

it('uses editable appearance plus identity and starts a recoverable job', async () => {
  let current = null
  portraitGenerationApi.latest.mockImplementation(async () => current)
  portraitGenerationApi.start.mockImplementation(async request => { current = { id: 'job', status: 'queued', brief: request }; return current })
  render(<Editor />)
  expect(await screen.findByRole('button', { name: '根据外貌生成立绘' })).toBeDisabled()
  fireEvent.click(screen.getByText('从背景故事复制，再调整外貌'))
  fireEvent.click(screen.getByText('根据外貌生成立绘'))
  await waitFor(() => expect(portraitGenerationApi.start).toHaveBeenCalledWith(expect.objectContaining({
    character_id: 'hero', gender: 'female', race: 'Elf', appearance_description: '银白短发，琥珀眼睛，穿绿色旅行斗篷。', request_id: expect.any(String),
  })))
  expect(await screen.findByRole('status')).toHaveTextContent('可以离开页面')
})

it('restores a finished candidate without changing the current portrait until adoption', async () => {
  portraitGenerationApi.latest.mockResolvedValue({ id: 'job', status: 'ready', asset_id: 'generated', brief: { appearance_description: 'Silver hair' } })
  const changed = vi.fn()
  render(<Editor onChange={changed} />)
  expect(await screen.findByTestId('candidate')).toHaveTextContent('generated')
  expect(changed).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('使用这张立绘'))
  expect(changed).toHaveBeenCalledWith(expect.objectContaining({ appearance_description: 'Silver hair', portrait: expect.objectContaining({ source: 'upload', asset_id: 'generated' }) }))
  expect(screen.getByText('已选用，保存角色后生效')).toBeDisabled()
  expect(portraitGenerationApi.start).not.toHaveBeenCalled()
})

it('keeps an uncertain submission from being automatically charged again', async () => {
  portraitGenerationApi.start.mockRejectedValue(new Error('连接中断'))
  render(<Editor />)
  await screen.findByText('根据外貌生成立绘')
  fireEvent.click(screen.getByText('从背景故事复制，再调整外貌'))
  fireEvent.click(screen.getByText('根据外貌生成立绘'))
  expect(await screen.findByRole('alert')).toHaveTextContent('连接中断')
  expect(screen.getByText('根据外貌生成立绘')).toBeDisabled()
  expect(portraitGenerationApi.start).toHaveBeenCalledTimes(1)
  portraitGenerationApi.latest.mockResolvedValue({ id: 'job', status: 'generating' })
  fireEvent.click(screen.getByText('刷新生成状态'))
  expect(await screen.findByRole('status')).toHaveTextContent('正在绘制')
  expect(portraitGenerationApi.start).toHaveBeenCalledTimes(1)
})
