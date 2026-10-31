import { describe,expect,it,vi } from 'vitest'
import { fireEvent,render,screen } from '@testing-library/react'
import HeldCastingItems from '../HeldCastingItems'

describe('holy symbol physical placement',()=>{
  const symbol={name:'Holy Symbol',instance_id:'symbol',quantity:1}
  const shield={name:'Shield',instance_id:'shield',equipped:true}
  it('binds both real item and shield snapshots without changing the held-item command',()=>{
    const onChange=vi.fn(),onHolySymbolChange=vi.fn()
    render(<HeldCastingItems character={{equipment:{gear:['Rope',symbol],shield}}} onChange={onChange} onHolySymbolChange={onHolySymbolChange}/> )
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    fireEvent.click(screen.getByRole('button',{name:'固定圣徽到盾牌'}))
    expect(onHolySymbolChange).toHaveBeenCalledExactlyOnceWith({source:'gear',item_index:1,item_snapshot:symbol,shield_snapshot:shield,placement:'shield'})
    expect(onChange).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button',{name:'佩戴 圣徽'}))
    expect(onHolySymbolChange).toHaveBeenLastCalledWith({source:'gear',item_index:1,item_snapshot:symbol,placement:'worn_visible'})
  })
  it('offers a detached symbol even when the backpack has no casting items',()=>{
    const onHolySymbolChange=vi.fn(),attached={...shield,equipped:false,holy_symbol:symbol}
    render(<HeldCastingItems character={{equipment:{gear:[],shield:attached}}} onHolySymbolChange={onHolySymbolChange}/> )
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    expect(screen.getByText(/盾牌未装备，不能用于施法/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button',{name:'卸下盾牌圣徽'}))
    expect(onHolySymbolChange).toHaveBeenCalledExactlyOnceWith({source:'shield',item_index:0,item_snapshot:symbol,shield_snapshot:attached,placement:'stowed'})
  })
  it('disables shield preparation during combat and every change while recovery is pending',()=>{
    const {rerender}=render(<HeldCastingItems character={{equipment:{gear:[symbol],shield}}} inCombat onHolySymbolChange={vi.fn()}/> )
    fireEvent.click(screen.getByText('施法用品与手持物品'))
    expect(screen.getByRole('button',{name:'固定圣徽到盾牌'})).toBeDisabled()
    expect(screen.getByRole('button',{name:'佩戴 圣徽'})).toBeEnabled()
    rerender(<HeldCastingItems character={{equipment:{gear:[{...symbol,worn_visible:true}],shield}}} disabled onHolySymbolChange={vi.fn()}/> )
    expect(screen.getByRole('button',{name:'收起佩戴的圣徽'})).toBeDisabled()
    expect(screen.getByRole('button',{name:'拿出 圣徽'})).toBeDisabled()
  })
})
