import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MagicalSecretsChoices from '../MagicalSecretsChoices'
import MagicalSecretsLearningPanel from '../MagicalSecretsLearningPanel'
import { magicalSecretsPlan } from '../../utils/magicalSecrets'
import { buildLevelUpSpellChoicePlan } from '../../utils/levelUpSpellChoices'
import { createCharacterCommands } from '../../api/characterCommands'

const { learn } = vi.hoisted(() => ({ learn:vi.fn() }))
vi.mock('../../api/client', () => ({ charactersApi:{ learnMagicalSecrets:learn } }))
const spells = ['Fireball','Mending','Fire Bolt','Sacred Flame','Toll the Dead'].map((name,index) => ({
  name,spell_id:`spell-${index}`,level:index===0?3:0,...(index===4?{unavailable:'成分尚未核实'}:{}) }))
const options = { magical_secrets_rules:{spells, grants:{
  lore_6:{level:6,max_spell_level:3,counts_against_known:false},
  bard_10:{level:10,max_spell_level:5,counts_against_known:true},
  bard_14:{level:14,max_spell_level:7,counts_against_known:true},
  bard_18:{level:18,max_spell_level:9,counts_against_known:true},
},ordinary_capacity:{9:{known_spells:12},10:{known_spells:12},13:{known_spells:14},14:{known_spells:14},17:{known_spells:16},18:{known_spells:16}}},
spell_source_catalog:{'Toll the Dead':{books:['XGE']}}, spell_preparation_type:{Bard:'known'} }
const hero={id:'bard',char_class:'Bard',subclass:'Lore',level:6,known_spells:[],cantrips:[],
  spell_source_policy:{allowed_books:['PHB2014']},derived:{magical_secrets:{eligible:true,grants:[]}}}
beforeEach(()=>vi.clearAllMocks())

describe('2014 Magical Secrets player choices',()=>{
  it.each([[5,0],[6,1],[10,2],[14,3],[18,4]])('offers only attained grants at level %s',(level,count)=>{
    expect(magicalSecretsPlan({...hero,level},options,{}).groups).toHaveLength(count)
  })
  it('keeps Lore separate and rejects duplicate ordinary spells or cross-grant selections',()=>{
    expect(magicalSecretsPlan({...hero,subclass:'Valor'},options,{}).groups).toHaveLength(0)
    expect(magicalSecretsPlan({...hero,cantrips:['Mending']},options,{lore_6:['Fireball','Mending']}).valid).toBe(false)
    expect(magicalSecretsPlan({...hero,level:10},options,{lore_6:['Fireball','Mending'],bard_10:['Fire Bolt','Mending']}).valid).toBe(false)
    expect(magicalSecretsPlan(hero,options,{lore_6:['Fireball','Mending']},{exclude:['Fireball']}).valid).toBe(false)
  })
  it('requires explicit legacy adoption and never lets an already assigned source occupy a second grant',()=>{
    const old={...hero,level:10,known_spells:['Fireball'],derived:{magical_secrets:{eligible:true,
      grants:[{id:'lore_6',selected:[spells[0],spells[1]]}]}}}
    const plan=magicalSecretsPlan(old,options,{bard_10:['Fireball','Fire Bolt']},{adoptExisting:true})
    expect(plan.valid).toBe(false)
    expect(plan.groups[0].saved).toHaveLength(2)
    expect(magicalSecretsPlan({...hero,known_spells:['Fireball']},options,{lore_6:['Fireball','Mending']},{adoptExisting:true}).valid).toBe(true)
  })
  it('filters books and displays unresolved execution before saving',()=>{
    expect(magicalSecretsPlan(hero,options,{lore_6:['Toll the Dead','Mending']}).valid).toBe(false)
    const plan=magicalSecretsPlan({...hero,spell_source_policy:{allowed_books:['PHB2014','XGE']}},options,
      {lore_6:['Toll the Dead','Mending']})
    render(<MagicalSecretsChoices plan={plan} onChange={vi.fn()} />)
    expect(plan.valid).toBe(true)
    expect(screen.getByRole('status')).toHaveTextContent('成分尚未核实')
  })
  it.each([9,13,17])('reserves the two table entries instead of offering ordinary spells at %s -> next',level=>{
    const plan=buildLevelUpSpellChoicePlan({...hero,level,known_spells:['Fireball']},options)
    expect(plan.spellCapacity).toBe(0)
    expect(plan.canReplaceSpell).toBe(true)
    expect(plan.replacementKnownOptions).toContain('Fireball')
  })
  it('submits the selected grant and refreshes the actual character snapshot',async()=>{
    const changed=vi.fn()
    learn.mockResolvedValue({character_snapshot:{...hero,updated:true}})
    render(<MagicalSecretsLearningPanel character={hero} options={options} onChanged={changed} onError={vi.fn()} />)
    expect(screen.getByRole('button',{name:'确认魔法奥秘'})).toBeDisabled()
    fireEvent.change(screen.getByLabelText('本组选择'),{target:{value:'choose'}})
    fireEvent.change(screen.getByLabelText('知识学院 · 6级额外魔法奥秘 · 法术 1'),{target:{value:'Fireball'}})
    fireEvent.change(screen.getByLabelText('知识学院 · 6级额外魔法奥秘 · 法术 2'),{target:{value:'Mending'}})
    fireEvent.click(screen.getByRole('button',{name:'确认魔法奥秘'}))
    await waitFor(()=>expect(changed).toHaveBeenCalledWith({...hero,updated:true}))
    expect(learn).toHaveBeenCalledExactlyOnceWith('bard',{expected_level:6,
      magical_secrets:{lore_6:['Fireball','Mending']},adopt_existing:false})
  })
  it('keeps the exact unbound command through a response loss and a new client instance',async()=>{
    const memory=new Map(), storage={getItem:k=>memory.get(k)||null,setItem:(k,v)=>memory.set(k,v),removeItem:k=>memory.delete(k)}
    const api={get:vi.fn().mockResolvedValue(hero),post:vi.fn().mockRejectedValueOnce({status:503}).mockResolvedValue({eligible:true})}
    const commands=createCharacterCommands(api,()=>storage)
    await expect(commands.run('bard','post','magical-secrets',{expected_level:6,
      magical_secrets:{lore_6:['Fireball','Mending']},adopt_existing:true})).rejects.toMatchObject({status:503})
    const original=api.post.mock.calls[0]
    await createCharacterCommands(api,()=>storage).recover('bard')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(commands.pending('bard')).toBeNull()
  })
})
