import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import WorldArtLibrary from '../WorldArtLibrary'

describe('world art authoring', () => {
  it('builds an explicit reveal-gated appearance while filtering does not change the selected asset', () => {
    render(<MemoryRouter><WorldArtLibrary /></MemoryRouter>)
    fireEvent.change(screen.getByLabelText('素材类型'), { target: { value: 'monster' } })
    fireEvent.change(screen.getByLabelText('寻找立绘'), { target: { value: 'mimic' } })
    let config = JSON.parse(screen.getByLabelText('人物外观配置 JSON').value)
    expect(config.visual.asset_id).toBe('npc-guard-v1')
    fireEvent.click(screen.getByRole('button', { name: '选择拟形怪立绘' }))
    fireEvent.change(screen.getByLabelText('揭示外观所需的线索编号（可选）'), { target: { value: 'mimic-revealed' } })
    config = JSON.parse(screen.getByLabelText('人物外观配置 JSON').value)
    expect(config).toMatchObject({ id: 'harbor-guard', visual: { asset_id: 'monster-mimic-v1', requires_fact: 'mimic-revealed', visibility: { scope: 'party' } } })
    fireEvent.change(screen.getByLabelText('模组中的人物／生物编号'), { target: { value: '../../bad' } })
    expect(screen.getByRole('button', { name: '复制外观配置' })).toBeDisabled()
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })
})
