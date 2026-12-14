export default function LogFeedbackButton({ logId, content, onFeedback }) {
  if (!logId || !onFeedback) return null
  return (
    <button type="button" className="log-feedback-flag" aria-label="反馈这条日志" title="反馈这条日志"
      onClick={event => {
        event.stopPropagation()
        onFeedback({ id: logId, content })
      }}>⚑</button>
  )
}
