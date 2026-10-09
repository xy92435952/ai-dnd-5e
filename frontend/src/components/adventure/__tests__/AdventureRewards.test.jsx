import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import AdventureRewards from '../AdventureRewards'

describe('AdventureRewards', () => {
  it('keeps hidden rewards and other characters growth private', () => {
    const { container } = render(<AdventureRewards actor={{ id:'me', level:1 }} session={{ game_state:{
      loot_pool:{ items:[{ id:'secret',status:'hidden' }, { id:'legacy',status:'available',source:'key_rewards' }] },
      gameplay:{ progression:{ level_caps:{ other:2, me:1 } } },
    } }} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('opens the reward and growth flows, then removes completed prompts', () => {
    const loot=vi.fn(), grow=vi.fn()
    const session={ game_state:{ loot_pool:{ items:[{ id:'reward',status:'available',source:'key_rewards',discovered:true }] },
      gameplay:{ progression:{ level_caps:{ me:2 } } } } }
    const props={session,actor:{id:'me',name:'冒险者',level:1},onOpenLoot:loot,onOpenCharacter:grow}
    const {rerender}=render(<AdventureRewards {...props} />)
    expect(screen.getByText(/领取或分配后才会入账/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button',{name:'查看并分配报酬'}))
    fireEvent.click(screen.getByRole('button',{name:'查看角色成长'}))
    expect(loot).toHaveBeenCalledOnce()
    expect(grow).toHaveBeenCalledOnce()
    session.game_state.loot_pool.items[0].status='claimed'
    rerender(<AdventureRewards {...props} actor={{...props.actor,level:2}} />)
    expect(screen.queryByRole('region',{name:'冒险收获'})).not.toBeInTheDocument()
  })
})
