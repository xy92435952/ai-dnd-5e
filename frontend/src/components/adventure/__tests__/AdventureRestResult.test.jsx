import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import AdventureRestResult from '../AdventureRestResult'
import { formatRestSummary } from '../../../hooks/useAdventureActions'

describe('AdventureRestResult', () => {
  it.each(['completed', 'interrupted'])('keeps a %s weapon ritual distinct from the interrupted rest', status => {
    const result = { rest_type: 'long', status: 'interrupted', interrupted: true, elapsed_minutes: 120,
      characters: [{ character_id: 'knight', name: '骑士', hp_current: 1, hp_max: 28, hp_recovered: 0,
        weapon_bond: { status, name: '长剑', resolved_at_minute: status === 'completed' ? 60 : 30 } }] }
    render(<AdventureRestResult result={result} />)
    expect(screen.getByRole('status', { name: '休息结果' })).toHaveTextContent('休息被打断')
    const label = `武器绑定${status === 'completed' ? '已完成' : '未完成'}：长剑`
    expect(screen.getByRole('status', { name: '休息结果' })).toHaveTextContent(label)
    expect(formatRestSummary(result, 'long')).toContain(label)
    expect(screen.queryByText('长休完成')).not.toBeInTheDocument()
  })
})
