import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi } from 'vitest'
import SceneArtLibrary from '../SceneArtLibrary'

describe('SceneArtLibrary', () => {
  it('previews exactly the configuration the author copies, including an explicit neutral choice', async () => {
    const copy = vi.fn().mockResolvedValue()
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: copy } })
    const { container } = render(<MemoryRouter><SceneArtLibrary /></MemoryRouter>)
    fireEvent.click(screen.getByRole('button', { name: '选择自然洞穴插画' }))
    expect(container.querySelector('.adventure-scene-art img').src).toContain('cave-v1')
    fireEvent.change(screen.getByLabelText('环境类型'), { target: { value: 'harbor' } })
    expect(container.querySelector('.adventure-scene-art img').src).toContain('cave-v1')
    fireEvent.change(screen.getByLabelText('指定插画'), { target: { value: '' } })
    expect(container.querySelector('.adventure-scene-art img').src).toContain('harbor-v1')
    fireEvent.click(screen.getByRole('button', { name: '复制场景配置' }))
    await waitFor(() => expect(copy).toHaveBeenCalledWith(JSON.stringify({ visual: { environment: 'harbor' } }, null, 2)))
    fireEvent.change(screen.getByLabelText('指定插画'), { target: { value: 'none' } })
    expect(container.querySelector('.adventure-scene-art')).toBeNull()
    expect(JSON.parse(screen.getByLabelText('场景配置 JSON').value)).toEqual({ visual: { environment: 'harbor', asset_id: 'none' } })
  })
})
