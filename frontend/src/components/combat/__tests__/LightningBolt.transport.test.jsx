import { useRef, useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use:vi.fn() }, response: { use:vi.fn() } },
}) } }))
import { useCombatPageActions } from '../../../hooks/useCombatPageActions'
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'
import { gameApi } from '../../../api/client'
import SpellModal from '../SpellModal'
const spell = { name:'闪电箭', name_en:'Lightning Bolt', level:3, type:'damage', casting_time:'action',
  aoe:true, range:20, save:'dex', damage_dice:'8d6', desc:'100尺长、5尺宽直线闪电。' }
const combat = { combat_id:'lightning-transport', round_number:1, current_turn_index:0,
  turn_order:[{character_id:'caster'}], turn_states:{caster:{}}, grid_data:{},
  entities:{ caster:{id:'caster',name:'法师',hp_current:30}, ward:{id:'ward',name:'移动同伴',hp_current:30} },
  entity_positions:{caster:{x:5,y:5},ward:{x:2,y:5}} }
const noop=()=>{}
function Dialog({ ready=false, point='8_5' }) {
  const [busy,setBusy]=useState(false), [error,setError]=useState('')
  const processingRef=useRef(false)
  const common={sessionId:'lightning-session', playerId:'caster', selectedTarget:'ward', combat,
    isProcessing:busy, processingRef, canActThisTurn:true, setIsProcessing:setBusy, setError, addLog:noop}
  const actions=useCombatPageActions({...common,onLoadCombat:async()=>({combat})})
  const flow=useCombatSpellFlow({...common,isMultiplayer:true, playerSpellSlots:{'3rd':2},
    setSpellModalOpen:noop,setTurnState:noop,setCombat:noop,setPlayerSpellSlots:noop,setClassResources:noop,
    setSelectedTarget:noop,setCombatOver:noop,loadCombatSnapshot:async()=>{}})
  return <><p role="alert">{error}</p>{actions.checkNeedsRecovery && <button onClick={actions.handleRecoverCheck}>恢复原准备</button>}
    <SpellModal spells={[spell]} slots={{'3rd':2}} quickPick={spell.name} combat={combat}
      playerId="caster" selectedTarget="ward" aoeHover={point} onCast={flow.handleCastSpell}
      onReady={ready ? actions.handleReadySpell : undefined} onClose={noop}/></>
}
beforeEach(()=>{post.mockReset();sessionStorage.clear()})
afterEach(()=>{cleanup();sessionStorage.clear()})

it('recovers the original Ready relative direction and origin option through actual modal/page/check/client', async()=>{
  post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({narration:'准备完成'})
  const first=render(<Dialog ready />)
  fireEvent.click(await screen.findByRole('checkbox',{name:'包含施法者所在格'}))
  fireEvent.click(screen.getByRole('button',{name:'准备【闪电箭】'}))
  await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('Network Error'))
  expect(post.mock.calls[0][1]).toMatchObject({aoe_direction:'1_0',area_include_origin:true,target_id:'ward',spell_name:spell.name})
  expect(post.mock.calls[0][1]).not.toHaveProperty('aoe_center')
  first.unmount();render(<Dialog ready point="5_2" />)
  fireEvent.click(await screen.findByRole('button',{name:'恢复原准备'}))
  await waitFor(()=>expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
})

it('keeps original ordinary direction point and include choice through spell-flow retry and both serializers', async()=>{
  post.mockRejectedValueOnce(new Error('Network Error'))
    .mockResolvedValueOnce({pending_spell_id:'lightning-original',spell_name:spell.name})
    .mockResolvedValueOnce({action:'reaction_prompt'})
  const first=render(<Dialog />)
  fireEvent.click(await screen.findByRole('checkbox',{name:'包含施法者所在格'}))
  fireEvent.click(screen.getByRole('button',{name:'施放【闪电箭】'}))
  await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('Network Error'))
  expect(post.mock.calls[0][1]).toMatchObject({aoe_center:'8_5',area_include_origin:true,target_ids:['caster']})
  first.unmount();render(<Dialog point="5_2" />)
  fireEvent.click(await screen.findByRole('button',{name:'施放【闪电箭】'}))
  await waitFor(()=>expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])
  expect(post.mock.calls[2][1]).toEqual({pending_spell_id:'lightning-original'})
  await gameApi.castSpell('lightning-session',{spell_name:spell.name,area_include_origin:false})
  expect(post.mock.calls.at(-1)[1]).toHaveProperty('area_include_origin',false)
  await gameApi.spellRoll('lightning-session',{spell_name:'旧法术'})
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('area_include_origin')
})
