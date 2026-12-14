import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import LocationMapModal from '../LocationMapModal'

const GRAPH = {
  current_location_id: 'yard',
  nodes: [
    { id: 'gate', name: 'Gatehouse', description: 'Stone entry.', visited: true },
    { id: 'yard', name: 'Training Yard', description: 'Low walls.', visited: true, encounter_template_ids: ['enc_yard'] },
    { id: 'vault', name: 'Vault', description: 'Sealed door.', visited: false },
  ],
  edges: [
    { from: 'gate', to: 'yard', type: 'sequence' },
    { from: 'yard', to: 'vault', type: 'locked', locked: true },
  ],
  encounter_templates: [{
    id: 'enc_yard',
    location_id: 'yard',
    status: 'available',
    name: 'Construct Patrol',
    xp_budget: 300,
    difficulty_hint: 'moderate',
    enemy_names: ['Clockwork Construct'],
    enemy_roles: [{ name: 'Clockwork Construct', role: 'defender' }],
    terrain: ['low walls'],
    cover: ['barricades'],
    objectives: ['Hold the yard'],
    hazards: ['sparking conduit'],
    reward_hints: ['Gate Token'],
    tactics: 'Force intruders into the open.',
  }],
}

const PUBLIC_GRAPH = {
  ...GRAPH,
  encounter_templates: GRAPH.encounter_templates.map(template => ({
    ...template,
    public: true,
  })),
}

describe('LocationMapModal', () => {
  it('展开图钉，从远处目标只提交当前地点的下一段路', () => {
    const travel = vi.fn(), close = vi.fn()
    const graph = {
      current_location_id: 'a',
      nodes: [
        { id: 'a', name: '城门', visited: true, pins: {
          npcs: [{ id: 'n', name: '哨兵' }], objects: [{ id: 'o', name: '吊桥' }], clues: [{ id: 'c', title: '钥匙印' }] } },
        { id: 'b', name: '市集', visited: true }, { id: 'c', name: '古塔', fog_state: 'frontier', description: '内有隐秘守卫' },
      ],
      edges: [{ from: 'a', to: 'b' }, { from: 'b', to: 'c', dc: 17 }],
    }
    render(<LocationMapModal graph={graph} onTravel={travel} onClose={close} />)
    for (const name of ['哨兵', '吊桥', '钥匙印']) expect(screen.getByText(name)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '古塔 迷雾前沿' }))
    expect(screen.queryByText('内有隐秘守卫')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /打通前往/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '前往「市集」' }))
    expect(travel).toHaveBeenCalledExactlyOnceWith('前往「市集」')
    expect(close).toHaveBeenCalledOnce()
  })

  it('renders the current map without exposing hidden future locations or encounter details', () => {
    render(<LocationMapModal graph={GRAPH} onClose={() => {}} />)

    expect(screen.getByRole('heading', { name: '羊皮卷地城图' })).toBeInTheDocument()
    expect(screen.getAllByText('Training Yard').length).toBeGreaterThan(0)
    expect(screen.getByLabelText('地城图')).toBeInTheDocument()
    const currentNode = screen.getByLabelText('Training Yard 当前所在 已踏足')
    expect(currentNode).toBeInTheDocument()
    expect(currentNode).toHaveClass('location-map-node', 'current', 'selected', 'visited')
    expect(currentNode).not.toHaveClass('has-encounter')
    expect(currentNode.style.left).toBe('')
    expect(currentNode.style.top).toBe('')
    expect(currentNode).toHaveStyle({
      '--location-map-node-x': '88%',
      '--location-map-node-y': '50%',
    })
    expect(screen.queryByLabelText('Vault 迷雾前沿')).not.toBeInTheDocument()

    const summary = screen.getByLabelText('地图概览')
    expect(within(summary).getAllByText('2').length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText('遭遇')).not.toBeInTheDocument()

    expect(screen.getByRole('heading', { name: '通路与出口' })).toBeInTheDocument()
    const status = screen.getByLabelText('地点概况 · Training Yard')
    expect(status).toHaveAttribute('aria-live', 'polite')
    expect(within(status).getByText('焦点')).toBeInTheDocument()
    expect(within(status).getByText('所在')).toBeInTheDocument()
    expect(within(status).getByText('路线')).toBeInTheDocument()
    expect(within(status).getByText('当前所在')).toBeInTheDocument()
    expect(within(status).getByText('1 条出口')).toBeInTheDocument()
    expect(within(status).getByText('暂无已知遭遇')).toBeInTheDocument()
    const exitSummary = screen.getByLabelText('出口概览')
    expect(within(exitSummary).getByText('1')).toBeInTheDocument()
    expect(within(exitSummary).getByText('出口')).toBeInTheDocument()
    const routeList = screen.getByRole('list', { name: '通路起点 · Training Yard' })
    expect(within(routeList).getByText('Gatehouse')).toBeInTheDocument()
    expect(within(routeList).getByText('已探明通路')).toBeInTheDocument()
    expect(within(routeList).getByText('下一步 · 前往「Gatehouse」')).toBeInTheDocument()
    expect(within(routeList).getByText('相连通路')).toBeInTheDocument()
    expect(screen.queryByText('上锁')).not.toBeInTheDocument()
    expect(screen.queryByText('Construct Patrol')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('此地已知遭遇')).not.toBeInTheDocument()
    expect(screen.queryByText('中等')).not.toBeInTheDocument()
    expect(screen.queryByText('300 经验')).not.toBeInTheDocument()
    expect(screen.queryByText('low walls')).not.toBeInTheDocument()
    expect(screen.queryByText('sparking conduit')).not.toBeInTheDocument()
    expect(screen.queryByText('Gate Token')).not.toBeInTheDocument()
    expect(screen.queryByText('Force intruders into the open.')).not.toBeInTheDocument()
  })

  it('selects a different discovered location without changing the current marker', () => {
    render(<LocationMapModal graph={GRAPH} onClose={() => {}} />)

    fireEvent.click(screen.getByRole('button', { name: 'Gatehouse 已踏足' }))

    expect(screen.getByRole('button', { name: 'Gatehouse 已踏足' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('heading', { name: '已选地点' })).toBeInTheDocument()
    expect(screen.getByText('Stone entry.')).toBeInTheDocument()
    const status = screen.getByLabelText('地点概况 · Gatehouse')
    expect(within(status).getByText('可以抵达')).toBeInTheDocument()
    expect(within(status).getByText('1 条出口')).toBeInTheDocument()
    expect(within(status).getByText('暂无已知遭遇')).toBeInTheDocument()
    const travel = screen.getByLabelText('从当前位置出发')
    expect(within(travel).getByText('可以抵达')).toBeInTheDocument()
    expect(within(travel).getByText('1 步')).toBeInTheDocument()
    expect(within(travel).getByText('Training Yard → Gatehouse')).toBeInTheDocument()
    expect(within(travel).getByText('下一步 · 前往「Gatehouse」')).toBeInTheDocument()
  })

  it('shows selected-location exit gates without revealing hidden routes', () => {
    render(<LocationMapModal graph={{
      current_location_id: 'yard',
      nodes: [
        { id: 'yard', name: 'Training Yard', visited: true },
        { id: 'armory', name: 'Armory', discovered: true },
        { id: 'secret', name: 'Secret Vault', visited: false },
      ],
      edges: [
        {
          id: 'yard-armory',
          from: 'yard',
          to: 'armory',
          type: 'locked',
          locked: true,
          requires_key: 'Bronze Key',
          check_type: 'thieves_tools',
          dc: 15,
        },
        { id: 'yard-secret', from: 'yard', to: 'secret', type: 'hidden', hidden: true },
      ],
    }} onClose={() => {}} />)

    const routeList = screen.getByRole('list', { name: '通路起点 · Training Yard' })
    expect(within(routeList).getByText('Armory')).toBeInTheDocument()
    expect(within(routeList).getByText('受阻通路 · 需要Bronze Key 或 盗贼工具 DC 15')).toBeInTheDocument()
    expect(within(routeList).getByText('下一步 · 使用Bronze Key 或 尝试盗贼工具 DC 15')).toBeInTheDocument()
    expect(within(routeList).getByText('上锁')).toBeInTheDocument()
    expect(within(routeList).getByText('钥匙 · Bronze Key')).toBeInTheDocument()
    expect(within(routeList).getByText('盗贼工具 DC 15')).toBeInTheDocument()
    const exitSummary = screen.getByLabelText('出口概览')
    expect(within(exitSummary).getByText('受阻')).toBeInTheDocument()
    expect(within(exitSummary).getByText('前沿')).toBeInTheDocument()
    expect(screen.queryByText('Secret Vault')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Armory 迷雾前沿' }))
    const status = screen.getByLabelText('地点概况 · Armory')
    expect(within(status).getByText('受阻通路')).toBeInTheDocument()
    const travel = screen.getByLabelText('从当前位置出发')
    expect(within(travel).getByText('受阻通路')).toBeInTheDocument()
    expect(within(travel).getByText('受阻通路 · 需要Bronze Key 或 盗贼工具 DC 15')).toBeInTheDocument()
    expect(within(travel).getByText('Training Yard → Armory')).toBeInTheDocument()
    expect(within(travel).getByText('下一步 · 使用Bronze Key 或 尝试盗贼工具 DC 15')).toBeInTheDocument()
  })

  it('does not surface hidden encounter selection controls', () => {
    const onSelectEncounter = vi.fn()
    render(<LocationMapModal graph={GRAPH} onSelectEncounter={onSelectEncounter} onClose={() => {}} />)

    expect(screen.queryByRole('button', { name: '选为下场遭遇' })).not.toBeInTheDocument()
    expect(onSelectEncounter).not.toHaveBeenCalled()
  })

  it('selects an available public encounter template', () => {
    const onSelectEncounter = vi.fn()
    render(<LocationMapModal graph={PUBLIC_GRAPH} onSelectEncounter={onSelectEncounter} onClose={() => {}} />)

    const status = screen.getByLabelText('地点概况 · Training Yard')
    expect(within(status).getByText('1 场已知遭遇')).toBeInTheDocument()
    const encounters = screen.getByLabelText('此地已知遭遇')
    expect(encounters).toHaveAttribute('aria-live', 'polite')
    expect(within(encounters).getByText('可选作下场战斗的遭遇。')).toBeInTheDocument()
    expect(within(encounters).getByRole('group', { name: '遭遇操作 · Construct Patrol' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '选为下场遭遇' }))

    expect(onSelectEncounter).toHaveBeenCalledTimes(1)
    expect(onSelectEncounter).toHaveBeenCalledWith('enc_yard')
  })

  it('keeps public encounters readable but blocks selection while sync is reconnecting', () => {
    const onSelectEncounter = vi.fn()
    render(
      <LocationMapModal
        graph={PUBLIC_GRAPH}
        disabled
        disabledReason="房间正在重新同步，请恢复连接后再选择遭遇。"
        onSelectEncounter={onSelectEncounter}
        onClose={() => {}}
      />
    )

    expect(screen.getAllByText('Construct Patrol').length).toBeGreaterThan(0)
    const encounters = screen.getByLabelText('此地已知遭遇')
    const syncGuard = within(encounters).getByRole('status')
    expect(syncGuard).toHaveClass('multiplayer-sync-guard', 'adventure-modal-sync-guard')
    expect(within(syncGuard).getByText('同步暂停')).toBeInTheDocument()
    expect(within(encounters).getAllByText('房间正在重新同步，请恢复连接后再选择遭遇。').length).toBeGreaterThanOrEqual(2)

    const selectButton = screen.getByRole('button', { name: '选为下场遭遇' })
    expect(selectButton).toBeDisabled()
    expect(selectButton).toHaveAttribute('title', '房间正在重新同步，请恢复连接后再选择遭遇。')
    fireEvent.click(selectButton)

    expect(onSelectEncounter).not.toHaveBeenCalled()
  })

  it('shows public encounter environment pressure without private details', () => {
    render(<LocationMapModal graph={{
      current_location_id: 'yard',
      selected_encounter_template_id: 'enc_yard',
      nodes: [
        { id: 'yard', name: 'Training Yard', visited: true, encounter_template_ids: ['enc_yard'] },
      ],
      encounter_templates: [{
        id: 'enc_yard',
        location_id: 'yard',
        status: 'available',
        public: true,
        name: 'Construct Patrol',
        difficulty_hint: 'moderate',
        xp_budget: 300,
        environment_pressure: {
          pressure: 'heavy',
          hazards: 1,
          objectives: 1,
          cover: 1,
          terrain: 1,
          authored_cells: 5,
        },
      }],
    }} onClose={() => {}} />)

    const encounters = screen.getByLabelText('此地已知遭遇')
    const summary = screen.getByLabelText('地图概览')
    expect(within(summary).getByText('已选定')).toBeInTheDocument()
    expect(within(summary).getByText('Construct Patrol')).toBeInTheDocument()
    expect(within(encounters).getByText('Construct Patrol')).toBeInTheDocument()
    expect(within(encounters).getByText('环境 · 严峻')).toBeInTheDocument()
    expect(within(encounters).getByText('险情 1')).toBeInTheDocument()
    expect(within(encounters).getByText('目标 1')).toBeInTheDocument()
    expect(within(encounters).getByText('地形 2')).toBeInTheDocument()
    expect(within(encounters).getByText('地格 5')).toBeInTheDocument()
    const readiness = within(encounters).getByLabelText('遭遇情报')
    expect(within(readiness).getByText('已选定')).toBeInTheDocument()
    expect(within(readiness).getByText('下场战斗生效')).toBeInTheDocument()
    expect(within(readiness).getByText('风险')).toBeInTheDocument()
    expect(within(readiness).getByText('中等')).toBeInTheDocument()
    expect(within(readiness).getByText('环境')).toBeInTheDocument()
    expect(within(readiness).getByText('严峻')).toBeInTheDocument()
    expect(within(readiness).getByText('敌情未明')).toBeInTheDocument()
    expect(within(encounters).getByText('已选为此地的下场遭遇。')).toBeInTheDocument()
    expect(screen.queryByText('sparking conduit')).not.toBeInTheDocument()
    expect(screen.queryByText('Hidden plan')).not.toBeInTheDocument()
  })

  it('previews public encounters on a selected non-current visible location', () => {
    const onSelectEncounter = vi.fn()
    render(<LocationMapModal graph={{
      current_location_id: 'yard',
      nodes: [
        { id: 'yard', name: 'Training Yard', visited: true },
        { id: 'armory', name: 'Armory', discovered: true, encounter_template_ids: ['enc_armory'] },
        { id: 'vault', name: 'Vault', visited: false, encounter_template_ids: ['enc_vault'] },
      ],
      edges: [{ id: 'yard-armory', from: 'yard', to: 'armory', type: 'route' }],
      encounter_templates: [
        {
          id: 'enc_armory',
          location_id: 'armory',
          status: 'available',
          public: true,
          name: 'Armory Ambush',
          enemy_names: ['Animated Armor'],
        },
        {
          id: 'enc_vault',
          location_id: 'vault',
          status: 'available',
          public: true,
          name: 'Vault Guardian',
        },
      ],
    }} onSelectEncounter={onSelectEncounter} onClose={() => {}} />)

    const routeSummary = screen.getByLabelText('出口概览')
    expect(within(routeSummary).getByText('沿途遭遇')).toBeInTheDocument()
    const routeList = screen.getByRole('list', { name: '通路起点 · Training Yard' })
    expect(within(routeList).getByText('Armory')).toBeInTheDocument()
    expect(within(routeList).getByText('Armory Ambush')).toBeInTheDocument()
    expect(within(routeList).getByText('遭遇 1')).toHaveClass('danger')

    const mapped = screen.getByRole('group', { name: '已知遭遇索引' })
    const mappedArmory = within(mapped).getByRole('button', { name: '查看Armory的遭遇' })
    expect(mappedArmory).toHaveAttribute('title', 'Armory Ambush')
    expect(mappedArmory).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(mappedArmory)
    expect(within(mapped).getByRole('button', { name: '查看Armory的遭遇' })).toHaveAttribute('aria-pressed', 'true')

    const travel = screen.getByLabelText('从当前位置出发')
    expect(within(travel).getByText('前方遭遇 · Armory Ambush')).toBeInTheDocument()
    const status = screen.getByLabelText('地点概况 · Armory')
    expect(within(status).getByText('已选地点')).toBeInTheDocument()
    expect(within(status).getByText('可以抵达')).toBeInTheDocument()
    expect(within(status).getByText('1 场已知遭遇')).toBeInTheDocument()
    const encounters = screen.getByLabelText('此地已知遭遇')
    expect(within(encounters).getByText('Armory Ambush')).toBeInTheDocument()
    expect(within(encounters).getByText('Animated Armor')).toBeInTheDocument()
    expect(within(encounters).getByText('就绪')).toBeInTheDocument()
    expect(within(encounters).getByText('可选为下场遭遇')).toBeInTheDocument()
    expect(within(encounters).getByText('已知敌人 1 名')).toBeInTheDocument()
    expect(within(encounters).getByText('抵达此地后才能选择。')).toBeInTheDocument()
    const selectButton = within(encounters).getByRole('button', { name: '先前往此地' })
    expect(selectButton).toBeDisabled()
    expect(selectButton).toHaveAttribute('title', '请先前往该地点，再选择此遭遇。')
    fireEvent.click(selectButton)
    expect(onSelectEncounter).not.toHaveBeenCalled()
    expect(screen.queryByText('Vault Guardian')).not.toBeInTheDocument()
  })

  it('closes through the header button', () => {
    const onClose = vi.fn()
    render(<LocationMapModal graph={GRAPH} onClose={onClose} />)

    fireEvent.click(screen.getByRole('button', { name: '合起地图' }))

    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
