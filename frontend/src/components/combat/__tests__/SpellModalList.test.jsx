import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import SpellModalList from '../SpellModalList'

describe('SpellModalList', () => {
  it('renders new Magic Missile casts as shared per-dart damage and automatic hits', () => {
    const spell = Object.freeze({ name: '魔法飞弹', name_en: 'Magic Missile', level: 1,
      type: 'damage', damage_dice: '3d4+3', upcast_dice: '1d4+1', range: 24,
      desc: '发射三枚自动命中的力场飞弹，各造成1d4+1力场伤害。' })
    render(<SpellModalList level={1} shownSpells={[spell]} cantrips={[]}
      caster={{ derived: { spell_attack_bonus: 7 } }} selectedSpell={spell}
      setSelectedSpell={vi.fn()} playerId="caster" selectedTarget="target"
      combat={{ entities: { caster: { derived: { spell_attack_bonus: 7 } },
        target: { name: '卫士', is_enemy: true, ac: 18 } } }} />)

    const card = screen.getByRole('option', { name: '已选择 魔法飞弹' })
    expect(card.querySelector('.spell-modal-list-output')).toHaveTextContent('1d4+1／枚（共享骰）')
    expect(within(card).getByText('自动命中')).toBeInTheDocument()
    expect(within(card).getByText('每枚伤害 1d4+1 · 全部飞弹共用一次伤害骰')).toBeInTheDocument()
    expect(within(card).getByText('自动命中 · 无需攻击检定或豁免')).toBeInTheDocument()
    expect(card).not.toHaveTextContent('3d4+3')
    expect(card).not.toHaveTextContent('法术攻击')
    expect(card).not.toHaveTextContent('AC 18')
    expect(spell.damage_dice).toBe('3d4+3')
  })

  it('refreshes the selected actor cantrip damage when control changes', () => {
    const props = { level: 0, playerId: 'knight', selectedSpell: null, setSelectedSpell: vi.fn(),
      cantrips: ['电击抓握'], shownSpells: [{ name: '电击抓握', type: 'damage', level: 0,
        damage_dice: '1d8', cantrip_scale: { 1: '1d8', 5: '2d8', 11: '3d8', 17: '4d8' } }] }
    const { rerender } = render(<SpellModalList {...props} caster={{ level: 5 }} combat={{ entities: { knight: { level: 5 } } }} />)
    expect(screen.getByText('伤害 2d8')).toBeInTheDocument()
    rerender(<SpellModalList {...props} caster={{ level: 17 }} combat={{ entities: { knight: { level: 17 } } }} />)
    expect(screen.getByText('伤害 4d8')).toBeInTheDocument()
    expect(screen.queryByText('伤害 2d8')).not.toBeInTheDocument()
  })
  it('surfaces spell rule tags before selection', () => {
    render(
      <SpellModalList
        level={3}
        shownSpells={[{
          name: 'Fireball',
          level: 3,
          type: 'damage',
          damage: '8d6',
          aoe: true,
          target_type: 'ground point',
          save: 'dex',
          half_on_save: true,
          casting_time: '1 action',
          range: '150 ft',
          desc: 'A bright streak flashes to a point you choose.',
        }]}
        cantrips={[]}
        selectedSpell={null}
        setSelectedSpell={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    const listbox = screen.getByRole('listbox', { name: '可选法术' })
    const fireball = within(listbox).getByRole('option', { name: '选择 Fireball' })
    expect(fireball).toHaveClass('spell-modal-list-item', 'is-damage')
    expect(fireball).toHaveAttribute('aria-selected', 'false')

    const tags = within(fireball).getByRole('list', { name: '法术规则 Fireball' })
    expect(within(tags).getByText('3环')).toBeInTheDocument()
    expect(within(tags).getByText('伤害')).toBeInTheDocument()
    expect(within(tags).getByText('范围')).toBeInTheDocument()
    expect(within(tags).getByText('地点')).toBeInTheDocument()
    expect(within(tags).getByText('敏捷豁免')).toBeInTheDocument()
    const preview = within(fireball).getByRole('list', { name: '法术预览 Fireball' })
    expect(within(preview).getByText('效果')).toBeInTheDocument()
    expect(within(preview).getByText('伤害 8d6')).toBeInTheDocument()
    expect(within(preview).getByText('结算')).toBeInTheDocument()
    expect(within(preview).getByText('敏捷豁免 · 成功减半')).toBeInTheDocument()
    expect(within(preview).getByText('时机')).toBeInTheDocument()
    expect(within(preview).getByText('1 动作 · 射程 150 ft')).toBeInTheDocument()
  })

  it('reports an empty spell list as a status message', () => {
    render(
      <SpellModalList
        level={0}
        shownSpells={[]}
        cantrips={[]}
        selectedSpell={null}
        setSelectedSpell={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    const status = screen.getByRole('status', { name: '法术列表状态' })
    expect(status).toHaveClass('spell-modal-list-empty')
    expect(status).toHaveTextContent('未习得戏法')
  })

  it('supports pointer, focus, and keyboard selection without changing spell contracts', () => {
    const setSelectedSpell = vi.fn()
    const onSpellHover = vi.fn()
    const fireBolt = {
      name: 'Fire Bolt',
      level: 0,
      type: 'damage',
      damage: '1d10',
    }
    const cureWounds = {
      name: 'Cure Wounds',
      level: 1,
      type: 'heal',
      heal: '1d8',
    }

    render(
      <SpellModalList
        level={0}
        shownSpells={[fireBolt, cureWounds]}
        cantrips={['Fire Bolt']}
        selectedSpell={fireBolt}
        setSelectedSpell={setSelectedSpell}
        onSpellHover={onSpellHover}
      />,
    )

    const fireBoltOption = screen.getByRole('option', { name: '已选择 Fire Bolt' })
    expect(fireBoltOption).toHaveClass('selected', 'is-cantrip')
    expect(fireBoltOption).toHaveAttribute('aria-selected', 'true')
    expect(fireBoltOption.querySelector('.spell-modal-list-cantrip')).toHaveTextContent('戏法')

    fireEvent.focus(fireBoltOption)
    expect(onSpellHover).toHaveBeenCalledWith(fireBolt)
    fireEvent.blur(fireBoltOption)
    expect(onSpellHover).toHaveBeenCalledWith(null)

    fireEvent.keyDown(fireBoltOption, { key: ' ' })
    expect(setSelectedSpell).toHaveBeenCalledWith(null)

    const cureOption = screen.getByRole('option', { name: '选择 Cure Wounds' })
    expect(cureOption).toHaveClass('is-heal')
    fireEvent.keyDown(cureOption, { key: 'Enter' })
    expect(setSelectedSpell).toHaveBeenCalledWith(cureWounds)

    fireEvent.click(cureOption)
    expect(setSelectedSpell).toHaveBeenCalledWith(cureWounds)
  })

  it('shows caster DC and spell attack bonus in pre-selection previews', () => {
    render(
      <SpellModalList
        level={1}
        shownSpells={[
          {
            name: 'Hold Person',
            level: 2,
            type: 'control',
            save: 'wis',
            casting_time: '1 action',
          },
          {
            name: 'Guiding Bolt',
            level: 1,
            type: 'damage',
            desc: 'Make a ranged spell attack.',
            casting_time: '1 action',
          },
        ]}
        cantrips={[]}
        caster={{ derived: { spell_save_dc: 15, spell_attack_bonus: 6 } }}
        selectedSpell={null}
        setSelectedSpell={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    expect(within(screen.getByLabelText('法术预览 Hold Person')).getByText('感知豁免 · DC 15')).toBeInTheDocument()
    expect(within(screen.getByLabelText('法术预览 Guiding Bolt')).getByText('法术攻击检定 · +6')).toBeInTheDocument()
  })

  it.each([
    { name: '毒液喷射', name_en: 'Poison Spray', save: 'con' },
    { name: '酸液飞溅', name_en: 'Acid Splash', save: 'dex' },
    { name: '霜能射线', name_en: 'Ray of Frost', attack_roll: true },
  ])('accepts a friendly creature in the $name card without inferring hostility from damage', spell => {
    const props = { level: 0, shownSpells: [{ ...spell, level: 0, type: 'damage' }],
      cantrips: [spell.name], playerId: 'caster', selectedTarget: 'ally', selectedSpell: null,
      setSelectedSpell: vi.fn(), combat: { entities: {
        caster: { id: 'caster', name: 'Wizard', derived: { spell_save_dc: 14, spell_attack_bonus: 6 } },
        ally: { id: 'ally', name: 'Fighter', is_enemy: false, hp_current: 20, ac: 16,
          derived: { saving_throws: { con: 4, dex: 2 } } },
      } } }
    const view = render(<SpellModalList {...props} />)
    const fit = within(screen.getByLabelText(`目标适配 ${spell.name}`))
    expect(fit.getByText('目标 Fighter')).toHaveClass('good')
    expect(fit.queryByText('目标不匹配')).not.toBeInTheDocument()
    view.rerender(<SpellModalList {...props} selectedTarget={null} />)
    expect(within(screen.getByLabelText(`目标适配 ${spell.name}`)).getByText('选目标')).toBeInTheDocument()
    expect(screen.queryByText('选敌方')).not.toBeInTheDocument()
  })

  it('retains an explicit enemy target requirement in the card', () => {
    const props = { level: 1, shownSpells: [{ name: 'Guiding Bolt', level: 1,
      type: 'damage', target_type: 'enemy' }], cantrips: [], playerId: 'caster',
      selectedSpell: null, selectedTarget: 'ally', setSelectedSpell: vi.fn(), combat: { entities: {
        ally: { id: 'ally', name: 'Fighter', is_enemy: false },
        enemy: { id: 'enemy', name: 'Cultist', is_enemy: true },
      } } }
    const view = render(<SpellModalList {...props} />)
    expect(within(screen.getByLabelText('目标适配 Guiding Bolt')).getByText('目标不匹配')).toHaveAttribute(
      'title', '此法术明确要求敌方目标，当前选中友方。')
    view.rerender(<SpellModalList {...props} selectedTarget="enemy" />)
    expect(within(screen.getByLabelText('目标适配 Guiding Bolt')).getByText('目标 Cultist')).toHaveClass('good')
  })

  it('shows selected target fit before choosing a spell', () => {
    render(
      <SpellModalList
        level={1}
        shownSpells={[
          {
            name: 'Cure Wounds',
            level: 1,
            type: 'heal',
            target_type: 'ally',
            heal: '1d8',
          },
          {
            name: 'Guiding Bolt',
            level: 1,
            type: 'damage',
            target_type: 'enemy',
            desc: 'Make a ranged spell attack.',
          },
          {
            name: 'Sacred Flame',
            level: 0,
            type: 'damage',
            target_type: 'enemy',
            damage: '1d8',
            save: 'dex',
          },
          {
            name: 'Fireball',
            level: 3,
            type: 'damage',
            aoe: true,
            damage: '8d6',
          },
        ]}
        cantrips={[]}
        combat={{
          entities: {
            'hero-1': {
              id: 'hero-1',
              name: 'Cleric',
              derived: { spell_attack_bonus: 6, spell_save_dc: 14 },
            },
            'enemy-1': {
              id: 'enemy-1',
              name: 'Cultist',
              is_enemy: true,
              ac: 15,
              derived: { saving_throws: { dex: 5 } },
              conditions: ['restrained'],
              condition_durations: { restrained: 2 },
            },
          },
        }}
        selectedTarget="enemy-1"
        playerId="hero-1"
        selectedSpell={null}
        setSelectedSpell={vi.fn()}
        onSpellHover={vi.fn()}
      />,
    )

    expect(within(screen.getByLabelText('目标适配 Cure Wounds')).getByText('目标不匹配')).toHaveAttribute(
      'title',
      '当前选中敌方；治疗或友方法术需要队友或自己。',
    )
    const guidingFit = screen.getByLabelText('目标适配 Guiding Bolt')
    expect(within(guidingFit).getByText('目标 Cultist')).toHaveAttribute(
      'title',
      '当前目标可用于此法术。',
    )
    expect(within(guidingFit).getByText('AC 15 · 9+ · 60%')).toHaveAttribute(
      'title',
      '法术攻击基础估算：AC 15 · d20 需 9+ · 约 60%。未包含临时掩护、优势/劣势或反应修正。',
    )
    expect(within(guidingFit).getByText('速度 0')).toHaveAttribute(
      'title',
      '移动速度降为 0。 来源：束缚 (2轮)。',
    )
    expect(within(guidingFit).getByText('受击优势')).toBeInTheDocument()
    expect(within(guidingFit).getByText('攻击劣势')).toBeInTheDocument()
    const sacredFit = screen.getByLabelText('目标适配 Sacred Flame')
    expect(within(sacredFit).getByText('9+ · 劣势 · 36%通过')).toHaveAttribute(
      'title',
      '目标豁免预估：敏捷豁免 +5 · d20 需 9+ · 劣势 · 约 36%通过。实际结算仍以后端骰子、条件和临时修正为准。',
    )
    expect(within(screen.getByLabelText('目标适配 Fireball')).getByText('选落点')).toHaveAttribute(
      'title',
      '范围法术通过战场落点决定目标。',
    )
  })
})
