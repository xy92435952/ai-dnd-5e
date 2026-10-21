import { afterEach, describe, it, expect, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import SpellModal from '../SpellModal'
import { aoeRadiusCells } from '../../../utils/combat'
afterEach(cleanup)
const combat={combat_id:'battle',entities:{hero:{name:'Hero',hp_current:20},enemy:{name:'Enemy',hp_current:20,is_enemy:true}},
  entity_positions:{hero:{x:5,y:5},enemy:{x:6,y:5}},grid_data:{'4_5':'wall'},turn_states:{hero:{}}}

describe('spell location choice',()=>{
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
