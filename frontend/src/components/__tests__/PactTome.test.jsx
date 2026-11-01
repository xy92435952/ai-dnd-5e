import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import PactTomeChoices from '../PactTomeChoices'
import PactTomeLearningPanel from '../PactTomeLearningPanel'
import { pactTomePlan } from '../../utils/pactTome'
import { buildCharacterCreateModel } from '../../utils/characterCreate'
import { getPlayerAvailableSpells } from '../../utils/combat'
import { createCharacterCommands } from '../../api/characterCommands'

const { learn } = vi.hoisted(() => ({ learn: vi.fn() }))
vi.mock('../../api/client', () => ({ charactersApi: { learnPactTome: learn } }))
const options = { pact_tome_rules: { level:3, cantrips:['Fire Bolt','Sacred Flame','Mending','Toll the Dead'] },
  spell_source_catalog:{ 'Toll the Dead':{books:['XGE']} },
  starting_spell_progression:{Warlock:{3:{cantrips:2,spells:4}}} }
const hero={id:'tome',char_class:'Warlock',level:3,spell_source_policy:{allowed_books:['PHB2014']},
  derived:{pact_tome:{eligible:true,selected:[],book_present:false}}}
beforeEach(()=>vi.clearAllMocks())

describe('2014 Tome choices and recovery',()=>{
  it('shows unresolved casting restrictions before committing a learning choice',()=>{
    const plan=pactTomePlan('Warlock',3,['Fire Bolt','Sacred Flame','Mending'],{
      ...options,pact_tome_rules:{...options.pact_tome_rules,unavailable:{Mending:'测试中的未核实成分'}}})
    render(<PactTomeChoices plan={plan} onChange={vi.fn()} />)
    expect(screen.getByRole('status')).toHaveTextContent('Mending：测试中的未核实成分。仍可保存学习选择。')
    expect(plan.valid).toBe(true)
  })
  it('never automatically chooses a boon and validates three distinct choices',()=>{
    const plan=pactTomePlan('Warlock',3,null,options,hero.spell_source_policy)
    const change=vi.fn()
    render(<PactTomeChoices plan={plan} onChange={change} />)
    expect(screen.getByLabelText('契约恩赐')).toHaveValue('')
    expect(screen.queryByLabelText('书契戏法 1')).not.toBeInTheDocument()
    expect(pactTomePlan('Warlock',2,[],options).active).toBe(false)
    expect(pactTomePlan('Wizard',3,[],options).active).toBe(false)
    expect(pactTomePlan('Warlock',3,['Mending','Mending','Fire Bolt'],options).valid).toBe(false)
    fireEvent.change(screen.getByLabelText('契约恩赐'),{target:{value:'tome'}})
    expect(change).toHaveBeenCalledWith(['','',''])
  })
  it('creates a separate optional selection without changing the class quota',()=>{
    const args={form:{name:'Tome',race:'Human',char_class:'Warlock',level:3,tome_cantrips:['Fire Bolt','','']},options,
      scoreMethod:'pointbuy',scores:{str:10,dex:10,con:14,int:8,wis:10,cha:16},
      chosenSkills:[],chosenCantrips:['Eldritch Blast','Chill Touch'],chosenSpells:[],chosenFeats:[]}
    const invalid=buildCharacterCreateModel(args)
    expect(invalid.step1Valid).toBe(false)
    const valid=buildCharacterCreateModel({...args,form:{...args.form,tome_cantrips:['Fire Bolt','Sacred Flame','Mending']}})
    expect(valid.step1Valid).toBe(true)
    expect(valid.cantripCount).toBe(2)
    expect(valid.spellCount).toBe(4)
  })
  it('submits all three selected spells and refreshes the character',async()=>{
    const changed=vi.fn(); learn.mockResolvedValue({character_snapshot:{...hero,updated:true}})
    render(<PactTomeLearningPanel character={hero} options={options} onChanged={changed} onError={vi.fn()} />)
    fireEvent.change(screen.getByLabelText('契约恩赐'),{target:{value:'tome'}})
    expect(screen.queryByRole('option',{name:'Toll the Dead'})).not.toBeInTheDocument()
    expect(screen.getByRole('button')).toBeDisabled()
    for (const [i,name] of ['Fire Bolt','Sacred Flame','Mending'].entries())
      fireEvent.change(screen.getByLabelText(`书契戏法 ${i+1}`),{target:{value:name}})
    fireEvent.click(screen.getByRole('button'))
    await waitFor(()=>expect(changed).toHaveBeenCalledWith({...hero,updated:true}))
    expect(learn).toHaveBeenCalledExactlyOnceWith('tome',{expected_level:3,tome_cantrips:['Fire Bolt','Sacred Flame','Mending']})
  })
  it.each(['combat','pending','other','corrupt'])('prevents duplicate or disallowed learning: %s',mode=>{
    const c={...hero,command_context:{combat_active:mode==='combat'},derived:{pact_tome:{...hero.derived.pact_tome,
      other_boon:mode==='other',error:mode==='corrupt'?'记录损坏':null}}}
    render(<PactTomeLearningPanel character={c} options={options} blocked={mode==='pending'} onChanged={vi.fn()} onError={vi.fn()} />)
    const button=screen.queryByRole('button')
    if(button) expect(button).toBeDisabled()
    else expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
  })
  it('keeps a missing book visible without permitting Tome-only casting',()=>{
    render(<PactTomeLearningPanel character={{...hero,derived:{pact_tome:{eligible:true,selected:['Fire Bolt'],book_present:false}}}} options={options} />)
    expect(screen.getByText(/影之书不在身边/)).toBeInTheDocument()
    const spells=[{name:'Fire Bolt',level:0}]
    const absent=getPlayerAvailableSpells({spells,tome:{selected:['Fire Bolt'],book_present:false}})
    expect(absent[0].learning_error).toContain('影之书不在身边')
    const independent=getPlayerAvailableSpells({spells,tome:{selected:['Fire Bolt'],book_present:false},
      cantripCasting:{'Fire Bolt':{spell_attack_bonus:5,spell_save_dc:13,learning_source:'class:Warlock'}}})
    expect(independent[0].learning_error).toBeUndefined()
    expect(independent[0].spell_attack_bonus).toBe(5)
  })
  it('recovers the exact original unbound learning command after a lost response',async()=>{
    const mem=new Map(); const storage={getItem:k=>mem.get(k)||null,setItem:(k,v)=>mem.set(k,v),removeItem:k=>mem.delete(k)}
    const api={get:vi.fn().mockResolvedValue(hero),post:vi.fn().mockRejectedValueOnce({status:503}).mockResolvedValue({selected:['Fire Bolt']})}
    const commands=createCharacterCommands(api,()=>storage)
    await expect(commands.run('tome','post','pact-tome',{expected_level:3,tome_cantrips:['Fire Bolt','Sacred Flame','Mending']})).rejects.toMatchObject({status:503})
    const original=api.post.mock.calls[0]
    await commands.recover('tome')
    expect(api.post.mock.calls[1]).toEqual(original)
    expect(commands.pending('tome')).toBeNull()
  })
})
