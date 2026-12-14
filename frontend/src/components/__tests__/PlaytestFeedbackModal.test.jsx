import { beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import PlaytestFeedbackModal from '../PlaytestFeedbackModal'
import LogLine from '../adventure/LogLine'
import DialogueHistoryView from '../DialogueHistoryView'
import { feedbackApi } from '../../api/client'

vi.mock('../../api/client', () => ({ feedbackApi: { mine: vi.fn(), submit: vi.fn() } }))

beforeEach(() => {
  vi.clearAllMocks()
  feedbackApi.mine.mockResolvedValue([{ id: 'previous', category: 'praise', comment: '上次的赞美', created_at: '2026-01-02' }])
  feedbackApi.submit.mockResolvedValue({ id: 'ticket-one', category: 'rules_bug', comment: '不应扣血',
    captured_log_count: 6, session_revision: 19, created_at: '2026-01-03' })
})

it('sends identifiers, never the quoted text, and displays the authoritative receipt', async () => {
  const close = vi.fn()
  render(<PlaytestFeedbackModal sessionId="s" revision={18} surface="adventure"
    target={{ id: 'log', content: '火球命中' }} onClose={close} />)
  expect(screen.getByText('火球命中')).toBeInTheDocument()
  expect(screen.getByText(/版本 #18/)).toBeInTheDocument()
  expect(await screen.findByText('上次的赞美')).toBeInTheDocument()
  fireEvent.click(screen.getByText('规则结算异常'))
  const submit = screen.getByText('提交反馈')
  expect(submit).toBeDisabled()
  fireEvent.change(screen.getByLabelText('反馈内容'), { target: { value: ' 不应扣血 ' } })
  fireEvent.click(submit)
  expect(await screen.findByText(/回执编号 ticket-one/)).toBeInTheDocument()
  expect(screen.getByText(/版本 #19/)).toBeInTheDocument()
  expect(feedbackApi.submit).toHaveBeenCalledWith({
    category: 'rules_bug', comment: '不应扣血', session_id: 's', target_log_id: 'log',
    client_context: expect.objectContaining({ surface: 'adventure' }),
  })
  fireEvent.click(screen.getByText('返回桌台'))
  expect(close).toHaveBeenCalledOnce()
})

it('retains the combat report after a failed submit', async () => {
  feedbackApi.submit.mockRejectedValueOnce(new Error('连接中断'))
  render(<PlaytestFeedbackModal sessionId="s" surface="combat" activeActorId="actor" />)
  fireEvent.change(screen.getByLabelText('反馈内容'), { target: { value: '卡住了' } })
  fireEvent.click(screen.getByText('提交反馈'))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('连接中断'))
  expect(screen.getByLabelText('反馈内容')).toHaveValue('卡住了')
  expect(feedbackApi.submit.mock.calls[0][0].client_context).toMatchObject({ surface: 'combat', active_actor_id: 'actor' })
})

it('targets the original log from the live list and the history view', () => {
  const onFeedback = vi.fn()
  const log = { id: 'log-id', role: 'whisper', content: '镜中有字', dice_result: { kind: 'passive_whisper' } }
  render(<><LogLine entry={log} onFeedback={onFeedback} />
    <DialogueHistoryView session={{ logs: [log] }} onFeedback={onFeedback} /></>)
  const flags = screen.getAllByRole('button', { name: '反馈这条日志' })
  expect(flags).toHaveLength(2)
  flags.forEach(flag => fireEvent.click(flag))
  expect(onFeedback.mock.calls).toEqual([[{ id: log.id, content: log.content }], [{ id: log.id, content: log.content }]])
})
