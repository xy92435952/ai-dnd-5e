import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import AdventureRestResult from '../AdventureRestResult'
import { formatRestSummary } from '../../../hooks/useAdventureActions'

describe('AdventureRestResult', () => {
  it('shows partial-minute elapsed time when a world event interrupts rest', () => {
    render(<AdventureRestResult result={{ interrupted: true, rest_type: 'short', elapsed_minutes: 0,
      elapsed_seconds: 54, interruption_reason: '警报响起' }} />)
    expect(screen.getByRole('status')).toHaveTextContent('经过 54 秒')
    expect(screen.getByRole('status')).toHaveTextContent('警报响起')
  })
  it('shows the original die and actual cleared conditions in the persistent result', () => {
    render(<AdventureRestResult result={{ kind: 'hit_die', characters: [{
      character_id: 'hero', name: '骑士', hp_current: 8, hp_max: 20, hit_dice_spent: 1,
      hit_die_rolls: [4], hit_dice_remaining: 1, hit_dice_total: 3, conditions_removed: ['restrained'],
    }] }} />)
    expect(screen.getByRole('status')).toHaveTextContent('生命骰结算')
    expect(screen.getByRole('status')).toHaveTextContent('掷骰 4')
    expect(screen.getByRole('status')).toHaveTextContent('剩余生命骰 1/3')
    expect(screen.getByRole('status')).toHaveTextContent('解除 束缚')
  })
  it.each(['completed','interrupted'])('keeps a %s Tome replacement distinct from the later rest interruption', status=>{
    const result={rest_type:'long',status:'interrupted',interrupted:true,elapsed_minutes:120,
      characters:[{character_id:'tome',name:'邪术师',hp_current:1,hp_max:24,pact_tome_replacement:{status}}]}
    render(<AdventureRestResult result={result} />)
    const label=status==='completed'?'影之书已重造，旧书已销毁':'影之书重造未完成'
    expect(screen.getByRole('status')).toHaveTextContent(label)
    expect(formatRestSummary(result,'long')).toContain(label)
  })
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
