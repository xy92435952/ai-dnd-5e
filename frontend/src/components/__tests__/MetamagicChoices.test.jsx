import { useState } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import MetamagicChoices from '../MetamagicChoices'
import MetamagicLearningPanel from '../MetamagicLearningPanel'
import { knownMetamagic, metamagicCapacity, metamagicPlan } from '../../utils/metamagic'
import { createCharacterCommands } from '../../api/characterCommands'

const { learn } = vi.hoisted(() => ({ learn: vi.fn() }))
vi.mock('../../api/client', () => ({ charactersApi: { learnMetamagic: learn } }))
const options = { quickened: { label: '瞬发法术', support: '部分施法支持' }, extended: { label: '延时法术' },
  distant: { label: '远程法术', support: '可记录学习；施法执行待接入' }, subtle: { label: '精妙法术', support: '施法执行待接入' } }

describe('2014 metamagic learning', () => {
  it.each([[2,0],[3,2],[9,2],[10,3],[17,4]])('counts level %s slots', (level,count) => {
    expect(metamagicCapacity('术士', level)).toBe(count)
    expect(metamagicCapacity('Fighter', level)).toBe(0)
  })
  it('preserves explicit empty choices and legacy defaults', () => {
    expect(knownMetamagic({ char_class:'Sorcerer', level:20 })).toEqual(['quickened','extended'])
    expect(knownMetamagic({ char_class:'Sorcerer', level:3, class_resources:{ metamagic_known:[] } })).toEqual([])
  })
  it('selects two at creation and explains unimplemented effects', () => {
    const onChange=vi.fn()
    function Harness() {
      const [selected,setSelected]=useState([])
      return <MetamagicChoices plan={metamagicPlan('Sorcerer',3,selected)} options={options}
        onChange={value => {setSelected(value);onChange(value)}} />
    }
    render(<Harness />)
    fireEvent.click(screen.getByLabelText('学习超魔 远程法术'))
    fireEvent.click(screen.getByLabelText('学习超魔 精妙法术'))
    expect(onChange).toHaveBeenLastCalledWith(['distant','subtle'])
    expect(screen.getByLabelText('学习超魔 瞬发法术')).toBeDisabled()
    expect(screen.getByText('可记录学习；施法执行待接入')).toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })
  it('locks earlier choices at advancement', () => {
    render(<MetamagicChoices plan={metamagicPlan('Sorcerer',10,undefined,['distant','subtle'])} options={options} onChange={vi.fn()} />)
    expect(screen.getByLabelText('学习超魔 远程法术')).toBeDisabled()
    expect(screen.getByLabelText('学习超魔 精妙法术')).toBeDisabled()
    expect(screen.getByLabelText('学习超魔 瞬发法术')).toBeEnabled()
    expect(screen.getByRole('status')).toHaveTextContent('选满 3 项')
  })
  it('fills a legacy slot without changing locked choices and updates current snapshot', async () => {
    const character={ id:'hero',char_class:'Sorcerer',level:10,class_resources:{sorcery_points:0} }
    const snapshot={...character,class_resources:{sorcery_points:0,metamagic_known:['quickened','extended','subtle']}}
    learn.mockResolvedValueOnce({character_snapshot:snapshot})
    const changed=vi.fn()
    render(<MetamagicLearningPanel character={character} options={options} onChanged={changed} onError={vi.fn()} />)
    fireEvent.click(screen.getByLabelText('学习超魔 精妙法术'))
    fireEvent.click(screen.getByRole('button',{name:'确认补选超魔'}))
    await waitFor(() => expect(changed).toHaveBeenCalledWith(snapshot))
    expect(learn).toHaveBeenCalledWith('hero',{expected_level:10,metamagic_choices:['quickened','extended','subtle']})
  })
  it('blocks learning during combat or unresolved requests', () => {
    render(<MetamagicLearningPanel character={{id:'hero',char_class:'Sorcerer',level:10,command_context:{combat_active:true}}}
      options={options} onChanged={vi.fn()} onError={vi.fn()} />)
    fireEvent.click(screen.getByLabelText('学习超魔 远程法术'))
    expect(screen.getByRole('button',{name:'确认补选超魔'})).toBeDisabled()
  })
  it.each([false,true])('preserves the exact learning command across response loss, bound=%s', async bound => {
    const data=new Map(), storage=()=>({getItem:key=>data.get(key)||null,setItem:(key,value)=>data.set(key,value),removeItem:key=>data.delete(key)})
    const character={id:'hero',session_id:bound?'session':null,command_context:bound?{expected_session_revision:7}:null}
    const api={get:vi.fn().mockResolvedValue(character),post:vi.fn().mockRejectedValueOnce(new Error('lost')).mockResolvedValue({known:['quickened','extended','subtle']})}
    const commands=createCharacterCommands(api,storage)
    await expect(commands.run('hero','post','metamagic',{expected_level:10,metamagic_choices:['quickened','extended','subtle']})).rejects.toThrow('lost')
    const original=api.post.mock.calls[0]
    expect(commands.pending('hero')).toBeTruthy()
    const fresh=createCharacterCommands(api,storage)
    await fresh.recover('hero')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(fresh.pending('hero')).toBeNull()
  })
})
