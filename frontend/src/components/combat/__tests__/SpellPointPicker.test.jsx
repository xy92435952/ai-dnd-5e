import { afterEach, describe, it, expect, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import SpellModal from '../SpellModal'
import { aoeRadiusCells } from '../../../utils/combat'
afterEach(cleanup)
const combat={combat_id:'battle',entities:{hero:{name:'Hero',hp_current:20},enemy:{name:'Enemy',hp_current:20,is_enemy:true}},
  entity_positions:{hero:{x:5,y:5},enemy:{x:6,y:5}},grid_data:{'4_5':'wall'},turn_states:{hero:{}}}

describe('spell location choice',()=>{
  it('keeps a touch-selected line direction after hover clears and submits that point',()=>{
    const cast=vi.fn(), reset=vi.fn()
    const spell={name:'闪电箭',name_en:'Lightning Bolt',level:3,type:'damage',aoe:true,aoe_shape:'line',damage:'8d6'}
    const props={spells:[spell],slots:{'3rd':2},quickPick:spell.name,playerId:'hero',combat,
      selectedTarget:'enemy',onCast:cast,onClose:vi.fn(),onReady:vi.fn(),onResetAoeCenter:reset}
    const {rerender}=render(<SpellModal {...props} aoeHover="7_5" />)
    fireEvent.click(screen.getByRole('button',{name:'Enemy 6,5 · 5 尺'}))
    rerender(<SpellModal {...props} aoeHover={null} />)
    const button=screen.getByRole('button',{name:'施放【闪电箭】'})
    expect(button).toBeEnabled()
    expect(screen.getByRole('button',{name:'准备【闪电箭】'})).toBeEnabled()
    expect(screen.getByText('选择相对施法者的方向点')).toBeInTheDocument()
    expect(screen.queryByText(/按当前生命值结算/)).not.toBeInTheDocument()
    fireEvent.click(button)
    expect(cast).toHaveBeenCalledWith(spell,3,{aoe_center:'6_5',area_include_origin:false})
    fireEvent.click(screen.getByRole('button',{name:'重新选择方向点'}))
    expect(reset).toHaveBeenCalledTimes(1)
    expect(button).toBeDisabled()
  })
  it('requires an unoccupied teleport point and sends that exact choice',()=>{
    const cast=vi.fn()
    const spell={name:'冥界步伐',name_en:'Misty Step',level:2,type:'utility',teleport_range:6,casting_time:'bonus_action'}
    render(<SpellModal spells={[spell]} slots={{'2nd':2}} quickPick={spell.name} playerId="hero" combat={combat} onCast={cast} onClose={()=>{}} />)
    const button=screen.getByRole('button',{name:'施放【冥界步伐】'})
    expect(button).toBeDisabled()
    expect(screen.getByRole('button',{name:'Enemy 6,5 · 5 尺'})).toBeDisabled()
    expect(screen.getByRole('button',{name:'阻挡 4,5 · 5 尺'})).toBeDisabled()
    fireEvent.click(screen.getByRole('button',{name:'空格 7,5 · 10 尺'}))
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(cast).toHaveBeenCalledWith(spell,2,{destination:'7_5'})
  })
  it('keeps Color Spray direction and the independent Ready trigger',()=>{
    const cast=vi.fn(), ready=vi.fn()
    const spell={name:'七彩喷射',name_en:'Color Spray',level:1,type:'control',aoe:true,
      template:'cone',range:0,hp_pool_dice:'6d10'}
    const props={spells:[spell],slots:{'2nd':1},quickPick:spell.name,playerId:'hero',combat,
      selectedTarget:'enemy',onCast:cast,onClose:vi.fn(),onReady:ready}
    const {rerender}=render(<SpellModal {...props} aoeHover="7_5" />)
    fireEvent.click(screen.getByRole('tab',{name:'2 环法术，可用 1'}))
    fireEvent.click(screen.getByRole('option',{name:'选择 七彩喷射'}))
    fireEvent.click(screen.getByRole('button',{name:'Enemy 6,5 · 5 尺'}))
    rerender(<SpellModal {...props} aoeHover={null} />)
    fireEvent.click(screen.getByLabelText('包含施法者所在格'))
    expect(screen.getByText(/8d10 生命池/)).toBeInTheDocument()
    expect(screen.getByText('+1 环 · 生命池增加 2d10')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button',{name:'施放【七彩喷射】'}))
    expect(cast).toHaveBeenCalledWith(spell,2,{aoe_center:'6_5',area_include_origin:true})
    fireEvent.click(screen.getByRole('button',{name:'准备【七彩喷射】'}))
    expect(ready).toHaveBeenCalledWith(spell,2,'enemy',{aoe_direction:'1_0',area_include_origin:true})
  })
  it('lets a player select a sleep center without leaving the modal',()=>{
    const cast=vi.fn()
    const spell={name:'睡眠',name_en:'Sleep',level:1,type:'utility',aoe:true,radius:4,hp_pool_dice:'5d8',desc:'90尺内选定一点周围20尺'}
    expect(aoeRadiusCells(spell)).toBe(4)
    render(<SpellModal spells={[spell]} slots={{'1st':2}} quickPick={spell.name} playerId="hero" combat={combat} onCast={cast} onClose={()=>{}} />)
    fireEvent.click(screen.getByRole('button',{name:'Enemy 6,5 · 5 尺'}))
    fireEvent.click(screen.getByRole('button',{name:'施放【睡眠】'}))
    expect(cast).toHaveBeenCalledWith(spell,1,{aoe_center:'6_5'})
  })
})
