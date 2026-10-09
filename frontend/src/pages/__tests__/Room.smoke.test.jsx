import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent, cleanup, act, within } from '@testing-library/react'
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom'

const {
  roomFixture,
  roomsGetMock,
  roomStartMock,
  setStartReadyMock,
  roomLeaveMock,
  roomKickMock,
  roomTransferMock,
  fillAiMock,
  focusGroupMock,
  wsConnectedMock,
  wsStatusMock,
  wsHandlers,
} = vi.hoisted(() => ({
  roomFixture: {
    session_id: 'sess-1',
    room_code: '234567',
    module_id: 'mod-1',
    save_name: '测试房间',
    host_user_id: 'me',
    max_players: 4,
    is_multiplayer: true,
    game_started: false,
    rules: { ruleset_id: 'dnd5e-2014', version: 1, house_rules: { ability_check_critical_outcomes: true } },
    dm_style: {
      label: '战术叙事',
      summary: '强调阵位与抉择。',
    },
    members: [
      { user_id: 'me', display_name: '我', role: 'host', character_id: 'c1', character_name: '战士', is_online: true },
      { user_id: 'u2', display_name: '队友', role: 'player', character_id: null, character_name: null, is_online: true },
    ],
    ai_companions: [],
    active_group_id: 'main',
    party_groups: [
      { id: 'main', name: '主队', location: '酒馆大厅', member_user_ids: ['me'] },
      { id: 'alley', name: '后巷组', location: '酒馆后巷', member_user_ids: ['u2'] },
    ],
    pending_actions_by_group: {
      main: [],
      alley: [{ user_id: 'u2', display_name: '队友', text: '我检查后门。' }],
    },
    group_readiness: {
      main: { me: 'drafting' },
      alley: { u2: 'ready' },
    },
    room_votes: [],
    start_ready_user_ids: [],
  },
  roomsGetMock: vi.fn(),
  roomStartMock: vi.fn(),
  setStartReadyMock: vi.fn(),
  roomLeaveMock: vi.fn(),
  roomKickMock: vi.fn(),
  roomTransferMock: vi.fn(),
  fillAiMock: vi.fn(),
  focusGroupMock: vi.fn(),
  wsConnectedMock: vi.fn(),
  wsStatusMock: vi.fn(),
  wsHandlers: { current: null },
}))

vi.mock('../../api/client', () => ({
  roomsApi: {
    get: roomsGetMock,
    start: roomStartMock,
    setStartReady: setStartReadyMock,
    leave: roomLeaveMock,
    kick: roomKickMock,
    transfer: roomTransferMock,
    fillAi: fillAiMock,
    focusGroup: focusGroupMock,
  },
}))

vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: (_sessionId, onEvent) => {
    wsHandlers.current = onEvent
    return { connected: wsConnectedMock(), status: wsStatusMock(), send: () => true }
  },
}))

import Room from '../Room'

function LobbyStateProbe() {
  const location = useLocation()
  return (
    <div data-testid="lobby-room-notice">
      {location.state?.roomNotice || ''}
    </div>
  )
}

describe('Room multiplayer lobby', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    wsHandlers.current = null
    wsConnectedMock.mockReturnValue(true)
    wsStatusMock.mockReturnValue({ state: 'connected', label: '同步在线', detail: '实时同步已连接。' })
    localStorage.setItem('user', JSON.stringify({ user_id: 'me', username: 'me', display_name: '我' }))
    roomsGetMock.mockResolvedValue(roomFixture)
    roomLeaveMock.mockResolvedValue({})
    roomKickMock.mockResolvedValue({})
    roomTransferMock.mockResolvedValue({})
    focusGroupMock.mockResolvedValue({ ...roomFixture, active_group_id: 'alley' })
  })

  it('shows readiness and party group focus controls', async () => {
    const { container } = render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/联机准备/)
    const roomPage = container.querySelector('.room-page')
    expect(roomPage?.tagName).toBe('MAIN')
    expect(roomPage).toHaveAttribute('aria-label', '多人房间大厅')
    const header = container.querySelector('.room-page-header')
    expect(header).toHaveAttribute('aria-label', '房间摘要')
    expect(header?.querySelector('.room-page-title')).toHaveTextContent(roomFixture.save_name)
    const roomCode = container.querySelector('.room-code-pill')
    expect(roomCode).toHaveAttribute('role', 'group')
    expect(roomCode).toHaveAttribute('aria-label', '房间码')
    expect(roomCode?.querySelector('.room-code-label')).toHaveTextContent('房间码')
    expect(roomCode?.querySelector('.room-code-value')).toHaveTextContent(roomFixture.room_code)
    expect(screen.getByRole('button', { name: '复制房间码' })).toHaveClass('room-code-copy')
    const rulesSummary = screen.getByText(/本团规则 · D&D 5e 2014/ )
    expect(rulesSummary).toHaveTextContent('探索暴击房规开启')
    fireEvent.click(rulesSummary)
    expect(screen.getByText('探索检定大成功／大失败房规：已开启')).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: /探索属性检定自然/ })).not.toBeInTheDocument()
    const dmStyle = screen.getByRole('note', { name: 'DM 风格' })
    expect(dmStyle).toHaveClass('room-dm-style')
    expect(dmStyle.querySelector('.room-dm-style-label')).toHaveTextContent('DM 风格：战术叙事')
    expect(dmStyle.querySelector('.room-dm-style-summary')).toHaveTextContent('强调阵位与抉择。')
    expect(dmStyle.querySelector('.room-dm-style-lock')).toHaveTextContent('开始后不可更改')
    expect(screen.getByText(/1\/2 已认领角色/)).toBeInTheDocument()
    expect(screen.getAllByText(/后巷组/).length).toBeGreaterThan(0)
    expect(screen.getByText(/队友 · 已确认/)).toBeInTheDocument()
    expect(screen.getByText('已就绪：后巷组 · 1 条待处理 · 全员已确认')).toBeInTheDocument()
    expect(screen.getByText(/我检查后门/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /设为焦点/ }))
    await waitFor(() => {
      expect(focusGroupMock).toHaveBeenCalledWith('sess-1', 'alley')
    })

    cleanup()
  })

  it('updates kick vote progress from room_state_updated websocket events', async () => {
    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(wsHandlers.current).toBeTypeOf('function')
    })

    act(() => {
      wsHandlers.current({
        type: 'room_state_updated',
        room: {
          ...roomFixture,
          room_votes: [{
            id: 'kick:u2',
            type: 'kick',
            target_user_id: 'u2',
            created_by_user_id: 'me',
            eligible_voter_user_ids: ['me', 'u3'],
            yes_user_ids: ['me'],
            threshold: 2,
            status: 'open',
          }],
        },
      })
    })

    expect(await screen.findByRole('button', { name: /1\/2/ })).toBeDisabled()

    cleanup()
  })

  it('does not let a stale room_state_updated event regress a newer room snapshot', async () => {
    roomsGetMock.mockResolvedValue({
      ...roomFixture,
      session_revision: 8,
      save_name: 'Revision Eight Room',
    })

    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByText('Revision Eight Room')).toBeInTheDocument()
    await waitFor(() => expect(wsHandlers.current).toEqual(expect.any(Function)))

    act(() => {
      wsHandlers.current({
        type: 'room_state_updated',
        event_id: 'room-7',
        session_revision: 7,
        room: {
          ...roomFixture,
          session_revision: 7,
          save_name: 'Stale Revision Seven Room',
        },
      })
    })

    expect(screen.getByText('Revision Eight Room')).toBeInTheDocument()
    expect(screen.queryByText('Stale Revision Seven Room')).not.toBeInTheDocument()

    cleanup()
  })

  it('routes readiness mutation snapshots through the shared revision coordinator', async () => {
    const initialRoom = {
      ...roomFixture,
      session_revision: 8,
      save_name: 'Revision Eight Room',
    }
    roomsGetMock.mockResolvedValueOnce(initialRoom)
    setStartReadyMock.mockResolvedValue({
      ...roomFixture,
      session_revision: 7,
      save_name: 'Stale Mutation Room',
      start_ready_user_ids: ['me'],
    })

    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByText('Revision Eight Room')).toBeInTheDocument()
    fireEvent.click(screen.getByTitle('确认准备'))

    await waitFor(() => expect(setStartReadyMock).toHaveBeenCalledWith('sess-1', true))
    expect(screen.getByText('Revision Eight Room')).toBeInTheDocument()
    expect(screen.queryByText('Stale Mutation Room')).not.toBeInTheDocument()
    expect(roomsGetMock).toHaveBeenCalledTimes(1)

    cleanup()
  })

  it('routes focus mutation snapshots through the shared revision coordinator', async () => {
    roomsGetMock.mockResolvedValueOnce({
      ...roomFixture,
      session_revision: 8,
      save_name: 'Revision Eight Room',
    })
    focusGroupMock.mockResolvedValueOnce({
      ...roomFixture,
      session_revision: 7,
      save_name: 'Stale Focus Room',
      active_group_id: 'alley',
    })

    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findByText('Revision Eight Room')).toBeInTheDocument()
    fireEvent.click(screen.getByTitle('设为当前焦点分队'))

    await waitFor(() => expect(focusGroupMock).toHaveBeenCalledWith('sess-1', 'alley'))
    expect(screen.getByText('Revision Eight Room')).toBeInTheDocument()
    expect(screen.queryByText('Stale Focus Room')).not.toBeInTheDocument()

    cleanup()
  })

  it('applies member presence websocket snapshots without refetching the room', async () => {
    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(wsHandlers.current).toBeTypeOf('function')
    })
    expect(roomsGetMock).toHaveBeenCalledTimes(1)

    act(() => {
      wsHandlers.current({
        type: 'member_offline',
        user_id: 'u2',
        members: [
          {
            user_id: 'me',
            display_name: 'Me',
            role: 'host',
            character_id: 'c1',
            character_name: 'Fighter',
            is_online: true,
          },
          {
            user_id: 'u2',
            display_name: 'Ally',
            role: 'player',
            character_id: 'c2',
            character_name: 'Wizard',
            is_online: false,
          },
        ],
      })
    })

    expect(roomsGetMock).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('Ally')).toBeInTheDocument()
    expect(screen.getByText(/Wizard/)).toBeInTheDocument()

    cleanup()
  })

  it('updates transferred host from websocket events without refetching the room', async () => {
    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(wsHandlers.current).toBeTypeOf('function')
    })
    expect(await screen.findByRole('button', { name: /开启冒险/ })).toBeInTheDocument()
    expect(screen.getByText(/★ 房主/)).toBeInTheDocument()
    expect(roomsGetMock).toHaveBeenCalledTimes(1)

    act(() => {
      wsHandlers.current({
        type: 'host_transferred',
        new_host_user_id: 'u2',
      })
    })

    expect(roomsGetMock).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('button', { name: /开启冒险/ })).not.toBeInTheDocument()
    const newHostCard = screen.getAllByText('队友')[0].closest('.panel-ornate')
    expect(within(newHostCard).getByText(/★ 房主/)).toBeInTheDocument()
    expect(screen.getByText(/等待房主开启冒险/)).toBeInTheDocument()

    cleanup()
  })

  it('routes dissolved rooms back to the lobby with an inline notice state', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
          <Route path="/lobby" element={<LobbyStateProbe />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(wsHandlers.current).toBeTypeOf('function')
    })

    act(() => {
      wsHandlers.current({ type: 'room_dissolved' })
    })

    expect(await screen.findByTestId('lobby-room-notice')).toHaveTextContent('房间已被解散')
    expect(alertSpy).not.toHaveBeenCalled()

    alertSpy.mockRestore()
    cleanup()
  })

  it('confirms room leave through the in-app confirmation dialog', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
          <Route path="/lobby" element={<div data-testid="lobby-page">Lobby</div>} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/联机准备/)
    fireEvent.click(screen.getByRole('button', { name: '⎋ 离开房间' }))

    const dialog = screen.getByRole('dialog', { name: '离开房间' })
    expect(dialog).toHaveClass('room-confirm-dialog')
    expect(screen.getByText('房主离开后会自动转让给下一位成员；如果没有其他成员，房间会解散。')).toHaveAttribute('id', 'room-confirm-desc')
    expect(screen.getByRole('group', { name: '离开房间确认操作' })).toHaveClass('room-confirm-actions')
    expect(roomLeaveMock).not.toHaveBeenCalled()
    expect(confirmSpy).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '取消' }))

    expect(screen.queryByRole('dialog', { name: '离开房间' })).not.toBeInTheDocument()
    expect(roomLeaveMock).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '⎋ 离开房间' }))
    fireEvent.click(screen.getByRole('button', { name: '确认离开' }))

    await waitFor(() => {
      expect(roomLeaveMock).toHaveBeenCalledWith('sess-1')
    })
    expect(await screen.findByTestId('lobby-page')).toBeInTheDocument()
    expect(confirmSpy).not.toHaveBeenCalled()

    confirmSpy.mockRestore()
    cleanup()
  })

  it('confirms host transfer through the in-app confirmation dialog', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/联机准备/)
    fireEvent.click(screen.getByRole('button', { name: '转让' }))

    const dialog = screen.getByRole('dialog', { name: '转让房主' })
    expect(dialog).toHaveClass('room-confirm-dialog')
    expect(dialog.querySelector('.room-confirm-panel')).toHaveAttribute('data-action', 'transfer')
    expect(screen.getByText('确认后该成员会成为新的房主，并接手启动冒险与成员管理权限。')).toHaveAttribute('id', 'room-confirm-desc')
    expect(screen.getByRole('group', { name: '转让房主确认操作' })).toHaveClass('room-confirm-actions')
    expect(roomTransferMock).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    expect(screen.queryByRole('dialog', { name: '转让房主' })).not.toBeInTheDocument()
    expect(roomTransferMock).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '转让' }))
    fireEvent.click(screen.getByRole('button', { name: '确认转让' }))
    await waitFor(() => {
      expect(roomTransferMock).toHaveBeenCalledWith('sess-1', 'u2')
    })
    expect(confirmSpy).not.toHaveBeenCalled()

    confirmSpy.mockRestore()
    cleanup()
  })

  it('confirms kick votes through the in-app confirmation dialog', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    await screen.findByText(/联机准备/)

    fireEvent.click(screen.getByRole('button', { name: '发起移出投票' }))
    const dialog = screen.getByRole('dialog', { name: '移出成员投票' })
    expect(dialog).toHaveClass('room-confirm-dialog')
    expect(dialog.querySelector('.room-confirm-panel')).toHaveAttribute('data-action', 'kick')
    expect(screen.getByText('这会发起或赞成移出该成员的投票，达到多数后才会执行。')).toHaveAttribute('id', 'room-confirm-desc')
    expect(screen.getByRole('group', { name: '移出成员确认操作' })).toHaveClass('room-confirm-actions')
    expect(roomKickMock).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '确认投票' }))

    await waitFor(() => {
      expect(roomKickMock).toHaveBeenCalledWith('sess-1', 'u2')
    })
    expect(confirmSpy).not.toHaveBeenCalled()

    confirmSpy.mockRestore()
    cleanup()
  })

  it('blocks lobby room mutations while websocket sync is unavailable', async () => {
    wsConnectedMock.mockReturnValue(false)
    wsStatusMock.mockReturnValue({
      state: 'reconnecting',
      label: '正在重连',
      detail: '服务器暂不可达或正在重启，正在自动重连。',
      retryInMs: 4000,
    })
    roomsGetMock.mockResolvedValue({
      ...roomFixture,
      members: [
        { user_id: 'me', display_name: '我', role: 'host', character_id: 'c1', character_name: '战士', is_online: true },
        { user_id: 'u2', display_name: '队友', role: 'player', character_id: 'c2', character_name: '法师', is_online: true },
      ],
      start_ready_user_ids: ['me', 'u2'],
    })

    render(
      <MemoryRouter initialEntries={['/room/sess-1']}>
        <Routes>
          <Route path="/room/:sessionId" element={<Room />} />
        </Routes>
      </MemoryRouter>
    )

    expect(await screen.findAllByText('同步暂停')).toHaveLength(2)
    expect(screen.getByText('同步中 · 暂停房间变更')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '设为焦点' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '转让' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '发起移出投票' })).toBeDisabled()
    const ready = screen.getByRole('button', { name: '✓ 已准备，取消' })
    const fillAi = screen.getByRole('button', { name: '✦ 召唤 2 位 AI 队友 ✦' })
    const start = screen.getByRole('button', { name: '✦ 开启冒险 ✦' })
    expect(ready).toBeDisabled()
    expect(fillAi).toBeDisabled()
    expect(start).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: '设为焦点' }))
    fireEvent.click(screen.getByRole('button', { name: '转让' }))
    fireEvent.click(screen.getByRole('button', { name: '发起移出投票' }))
    fireEvent.click(ready)
    fireEvent.click(fillAi)
    fireEvent.click(start)

    expect(focusGroupMock).not.toHaveBeenCalled()
    expect(roomStartMock).not.toHaveBeenCalled()
    expect(setStartReadyMock).not.toHaveBeenCalled()
    expect(fillAiMock).not.toHaveBeenCalled()

    cleanup()
  })
})
