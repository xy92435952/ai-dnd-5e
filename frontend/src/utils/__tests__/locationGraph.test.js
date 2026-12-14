import { describe, expect, it } from 'vitest'
import { getLocationGraphMap, getLocationGraphSummary } from '../locationGraph'

describe('locationGraph', () => {
  it('does not guess a redacted current room or invent travel from an old visited node', () => {
    const graph = {
      current_location_id: null,
      nodes: [{ id: 'dock', visited: true }, { id: 'well', fog_state: 'frontier' }],
      edges: [{ from: 'dock', to: 'well' }],
      encounter_templates: [
        { id: 'bell', location_id: 'well', name: '钟楼 Encounter', public: true },
        { id: 'gone', location_id: 'well', public: true, resolved_at: 'yesterday' },
      ],
    }
    const map = getLocationGraphMap(graph)
    expect(getLocationGraphSummary(graph)).toBeNull()
    expect(map.currentNode).toBeUndefined()
    expect(map.nodes[1].encounterNames).toEqual(['钟楼遭遇'])
    expect(map.nodes.every(node => node.travelPlan.status === 'unknown')).toBe(true)
  })

  it('summarizes only discovered locations and public routes', () => {
    expect(getLocationGraphSummary({
      current_location_id: 'yard',
      nodes: [
        { id: 'gate', name: 'Gatehouse', visited: true },
        { id: 'yard', name: 'Training Yard', description: 'Low walls.', visited: true, encounter_template_ids: ['enc_yard'] },
        { id: 'vault', name: 'Vault', visited: false },
      ],
      edges: [
        { from: 'gate', to: 'yard', type: 'sequence' },
        { from: 'yard', to: 'vault', type: 'sequence' },
      ],
      encounter_templates: [{
        id: 'enc_yard',
        location_id: 'yard',
        status: 'available',
        name: 'Construct Patrol',
        difficulty_hint: 'moderate',
        enemy_names: ['Clockwork Construct'],
      }],
    })).toEqual({
      currentName: 'Training Yard',
      currentDescription: 'Low walls.',
      visitedCount: 2,
      totalCount: 2,
      linkedNames: ['Gatehouse'],
      encounterCount: 0,
      nextEncounterName: '',
      nextEncounterDifficulty: '',
      nextEncounterEnemies: [],
      nextEncounterActive: false,
    })
  })

  it('summarizes an active current-location public encounter for the adventure hud', () => {
    expect(getLocationGraphSummary({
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
        enemy_names: ['Clockwork Construct'],
      }],
    })).toMatchObject({
      encounterCount: 1,
      nextEncounterName: 'Construct Patrol',
      nextEncounterDifficulty: 'moderate',
      nextEncounterEnemies: ['Clockwork Construct'],
      nextEncounterActive: true,
    })
  })

  it('returns null for missing graph data', () => {
    expect(getLocationGraphSummary(null)).toBe(null)
    expect(getLocationGraphSummary({ nodes: [] })).toBe(null)
  })

  it('builds a map model without hidden future nodes or hidden encounter markers', () => {
    const map = getLocationGraphMap({
      current_location_id: 'yard',
      selected_encounter_template_id: 'enc_yard',
      nodes: [
        { id: 'gate', name: 'Gatehouse', visited: true },
        { id: 'yard', name: 'Training Yard', visited: true, encounter_template_ids: ['enc_yard'] },
        { id: 'vault', name: 'Vault', visited: false },
      ],
      edges: [
        { from: 'gate', to: 'yard', type: 'sequence' },
        { from: 'yard', to: 'vault', type: 'locked', locked: true },
        { from: 'yard', to: 'secret', type: 'hidden', hidden: true, one_way: true },
      ],
      encounter_templates: [
        {
          id: 'enc_yard',
          location_id: 'yard',
          status: 'available',
          name: 'Yard Patrol',
          xp_budget: 300,
          terrain: ['balcony'],
          objectives: ['Hold the door'],
          hazards: ['falling stone'],
          enemy_roles: [{ name: 'Yard Guard', role: 'defender' }],
        },
      ],
    })

    expect(map.currentNode.name).toBe('Training Yard')
    expect(map.visitedCount).toBe(2)
    expect(map.totalCount).toBe(2)
    expect(map.encounterCount).toBe(0)
    expect(map.nodes.map(node => node.id)).toEqual(['gate', 'yard'])
    expect(map.nodes.find(node => node.id === 'yard')).toEqual(expect.objectContaining({
      current: true,
      encounterCount: 0,
      encounterNames: [],
    }))
    expect(map.edges.map(edge => [edge.from, edge.to])).toEqual([['gate', 'yard']])
    expect(map.edges.find(edge => edge.to === 'vault')).toBeUndefined()
  })

  it('builds selected-location route summaries with gates and checks', () => {
    const map = getLocationGraphMap({
      current_location_id: 'yard',
      nodes: [
        { id: 'yard', name: 'Training Yard', visited: true },
        { id: 'armory', name: 'Armory', discovered: true },
        { id: 'tower', name: 'Watchtower', visited: true },
        { id: 'secret', name: 'Secret Vault', discovered: true },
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
        {
          id: 'tower-yard',
          from: 'tower',
          to: 'yard',
          type: 'stairs',
          one_way: true,
        },
        {
          id: 'yard-secret',
          from: 'yard',
          to: 'secret',
          type: 'hidden',
          hidden: true,
        },
      ],
    })

    expect(map.currentNode.routes).toEqual([expect.objectContaining({
      id: 'yard-armory',
      destinationId: 'armory',
      destinationName: 'Armory',
      destinationVisited: false,
      label: '上锁通路',
      type: 'locked',
      locked: true,
      oneWay: false,
      requiresKey: 'Bronze Key',
      dc: 15,
      checkType: 'thieves_tools',
      tone: 'locked',
      guidance: '受阻通路 · 需要Bronze Key 或 盗贼工具 DC 15',
      actionHint: '下一步 · 使用Bronze Key 或 尝试盗贼工具 DC 15',
    })])
    expect(map.nodes.find(node => node.id === 'tower').routes).toEqual([expect.objectContaining({
      destinationId: 'yard',
      oneWay: true,
      tone: 'one-way',
      guidance: '单向通路',
      actionHint: '下一步 · 前往「Training Yard」（单向）',
    })])
  })

  it('builds route-from-current plans without using hidden routes', () => {
    const map = getLocationGraphMap({
      current_location_id: 'gate',
      nodes: [
        { id: 'gate', name: 'Gatehouse', visited: true },
        { id: 'yard', name: 'Training Yard', visited: true },
        { id: 'armory', name: 'Armory', discovered: true },
        { id: 'tower', name: 'Watchtower', discovered: true },
        { id: 'secret', name: 'Secret Vault', discovered: true },
      ],
      edges: [
        { id: 'gate-yard', from: 'gate', to: 'yard', type: 'route' },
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
        { id: 'tower-yard', from: 'tower', to: 'yard', type: 'stairs', one_way: true },
        { id: 'yard-secret', from: 'yard', to: 'secret', type: 'hidden', hidden: true },
      ],
    })

    expect(map.nodes.find(node => node.id === 'gate').travelPlan).toMatchObject({
      status: 'current',
      label: '当前所在',
      steps: 0,
      path: ['Gatehouse'],
    })
    expect(map.nodes.find(node => node.id === 'yard').travelPlan).toMatchObject({
      status: 'reachable',
      label: '可以抵达',
      steps: 1,
      path: ['Gatehouse', 'Training Yard'],
      nextAction: '下一步 · 前往「Training Yard」',
    })
    expect(map.nodes.find(node => node.id === 'armory').travelPlan).toMatchObject({
      status: 'gated',
      label: '受阻通路',
      detail: '受阻通路 · 需要Bronze Key 或 盗贼工具 DC 15',
      steps: 2,
      path: ['Gatehouse', 'Training Yard', 'Armory'],
      nextAction: '下一步 · 前往「Training Yard」',
      nextRoute: expect.objectContaining({ destinationId: 'yard' }),
      blocker: expect.objectContaining({ destinationId: 'armory', actionHint: '下一步 · 使用Bronze Key 或 尝试盗贼工具 DC 15' }),
    })
    expect(map.nodes.find(node => node.id === 'tower').travelPlan).toMatchObject({
      status: 'unknown',
      label: '尚无已知通路',
      path: [],
    })
    expect(map.nodes.find(node => node.id === 'secret').travelPlan).toMatchObject({
      status: 'unknown',
      label: '尚无已知通路',
      path: [],
    })
  })

  it('surfaces public encounter environment pressure as aggregate tags', () => {
    const map = getLocationGraphMap({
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
        name: 'Yard Patrol',
        environment_pressure: {
          pressure: 'heavy',
          hazards: 1,
          objectives: 1,
          cover: 1,
          terrain: 1,
          authored_cells: 5,
        },
      }],
    })

    expect(map.currentNode.encounters[0]).toMatchObject({
      environmentPressure: 'heavy',
      environmentPressureTags: ['环境 · 严峻', '险情 1', '目标 1', '地形 2', '地格 5'],
      intel: [
        { key: 'readiness', label: '已选定', detail: '下场战斗生效', tone: 'active' },
        { key: 'risk', label: '风险', detail: '未知', tone: 'muted' },
        { key: 'environment', label: '环境', detail: '严峻', tone: 'warn' },
        { key: 'intel', label: '情报', detail: '敌情未明', tone: 'muted' },
      ],
    })
    expect(map.activeEncounter).toEqual({
      id: 'enc_yard',
      name: 'Yard Patrol',
      difficulty: '',
      locationId: 'yard',
      locationName: 'Training Yard',
    })
  })

  it('includes public encounter templates on non-current visible locations', () => {
    const map = getLocationGraphMap({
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
        },
        {
          id: 'enc_vault',
          location_id: 'vault',
          status: 'available',
          public: true,
          name: 'Vault Guardian',
        },
      ],
    })

    expect(map.encounterCount).toBe(1)
    expect(map.nodes.find(node => node.id === 'armory')).toMatchObject({
      encounterCount: 1,
      encounterNames: ['Armory Ambush'],
    })
    expect(map.nodes.find(node => node.id === 'armory').encounters[0].intel).toEqual([
      { key: 'readiness', label: '就绪', detail: '可选为下场遭遇', tone: 'ready' },
      { key: 'risk', label: '风险', detail: '未知', tone: 'muted' },
      { key: 'environment', label: '环境', detail: '平稳', tone: '' },
      { key: 'intel', label: '情报', detail: '敌情未明', tone: 'muted' },
    ])
    expect(map.nodes.find(node => node.id === 'armory').travelPlan.encounterCue).toBe('前方遭遇 · Armory Ambush')
    expect(map.currentNode.routes[0]).toMatchObject({
      destinationId: 'armory',
      destinationEncounterCount: 1,
      destinationEncounterNames: ['Armory Ambush'],
      destinationActiveEncounter: false,
    })
    expect(map.nodes.find(node => node.id === 'vault')).toBeUndefined()
  })
})
