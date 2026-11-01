export default function AdventureRestRecovery({ pending, disabled, onRetry }) {
  if (!pending) return null
  const label = pending.kind === 'hit_die' ? '生命骰' : '休息'
  return <section className="adventure-rest-result" role="status" aria-label="休息操作恢复">
    <div><strong>上次{label}操作尚未确认</strong>
      <p>已保存的操作会取回原结果；尚未执行时，只有队伍状态未变才会继续原选择。</p>
    </div>
    <button className="btn-fantasy" disabled={disabled} onClick={onRetry}>确认上次{label}结果</button>
  </section>
}
