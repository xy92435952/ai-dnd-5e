import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import TokenArtLibrary from '../TokenArtLibrary'

describe('role and token preview', () => {
  it('previews a class, a neutral custom character and life states without changing a save', () => {
    render(<MemoryRouter><TokenArtLibrary /></MemoryRouter>)
    const preview = screen.getByRole('region', { name: '角色徽章预览' })
    fireEvent.click(screen.getByRole('button', { name: '预览法师徽章' }))
    expect(within(preview).getByRole('heading', { name: '法师' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '预览自订职业' }))
    expect(preview.querySelector('[data-crest="unknown"]')).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox', { name: '预览生命状态' }), { target: { value: 'dying' } })
    expect(preview.querySelector('[data-mark="dying"]')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '选择预览棋子 A2 星语者' }))
    expect(screen.getByRole('status')).toHaveTextContent('A2 · 星语者')
    expect(screen.getByRole('button', { name: /星语者，先攻/ })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.change(screen.getByRole('combobox', { name: '预览当前回合' }), { target: { value: 'c' } })
    expect(screen.getByRole('button', { name: /灰狼，先攻/ })).toHaveAttribute('aria-current', 'true')
    expect(screen.getByRole('link', { name: '下载濒死标记 SVG' })).toHaveAttribute('href', '/assets/token-kit-v1/dying.svg')
  })
})
