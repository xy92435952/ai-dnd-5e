export default function FeatherFallDescents({ descents }) {
  return (descents ?? []).filter(row => row.status !== 'landed').map(row => (
    <p key={row.character_id} role="status">
      {row.name || '角色'}：{row.status === 'descending'
        ? `距离落地 ${row.remaining_feet} 尺，羽落术剩余 ${row.remaining_rounds} 轮。`
        : `距落地 ${row.remaining_feet} 尺，等待确认坠落结果。`}
    </p>
  ))
}
