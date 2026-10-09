import { useEffect, useState } from 'react'

// One truthful waiting state; elapsed time is not a simulated completion percent.
export default function AdventureProgress({ resolved = false, hasAction = false }) {
  const [started] = useState(() => Date.now())
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000)
    return () => clearInterval(timer)
  }, [started])
  return <section className="adventure-progress" aria-label="行动处理进度">
    <div role="status"><strong>{resolved ? '检定已保存，正在生成后果' : hasAction ? '行动请求已保留，正在等待 DM 回应' : '正在处理队伍操作'}</strong>
      <p>{resolved ? '本次不会重新掷骰。你可以回看剧情和角色信息。' : '可以继续查看日志和角色信息，当前操作结束后再提交下一行动。'}</p>
      {seconds >= 30 && <p>本次等待较长。若请求失败，请使用结果确认入口恢复原行动。</p>}
    </div>
    <span className="adventure-progress-time" aria-live="off">已等待 {seconds} 秒</span>
  </section>
}
