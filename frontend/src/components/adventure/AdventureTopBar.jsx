import AudioControls from '../AudioControls'
/**
 * AdventureTopBar — Adventure 顶部章节条。
 */
function TopBarButton({
  children,
  label,
  title,
  onClick,
  disabled = false,
  tone = '',
}) {
  return (
    <button
      type="button"
      className={`btn-ghost adventure-topbar-button ${tone}`.trim()}
      onClick={onClick}
      disabled={disabled}
      title={title}
      aria-label={label || title || String(children || '')}
    >
      {children}
    </button>
  )
}

export default function AdventureTopBar({
  session,
  player,
  isLoading,
  canPrepareSpells,
  syncBlocked = false,
  syncBlockedReason = '',
  sharedMutationBlocked = false,
  sharedMutationBlockedReason = '',
  onHome,
  onCheckpoint,
  onShowHistory,
  onOpenJournal,
  onOpenRest,
  onOpenPrepare,
  onOpenCharacter,
  onFeedback,
  onOpenMap,
}) {
  const syncTitle = syncBlocked ? syncBlockedReason || '房间正在重新同步，请恢复连接后再操作。' : undefined
  const sharedTitle = sharedMutationBlocked ? sharedMutationBlockedReason || 'Only the current speaker can change shared campaign state.' : undefined
  const sharedMutationDisabled = isLoading || syncBlocked || sharedMutationBlocked
  const personalMutationDisabled = isLoading || syncBlocked
  const sharedMutationTitle = sharedTitle || syncTitle
  const loadingTitle = isLoading ? 'Adventure is loading.' : ''

  return (
    <header className="adventure-topbar" aria-label="冒险顶部工具栏">
      <div className="adventure-topbar-actions">
        <TopBarButton
          label="Home"
          title="Return to the home screen."
          onClick={onHome}
        >
          ◄ 主页
        </TopBarButton>
        <TopBarButton
          label="Save checkpoint"
          onClick={onCheckpoint}
          disabled={sharedMutationDisabled}
          title={sharedMutationTitle || loadingTitle || '保存战役 checkpoint'}
        >
          ● 存档
        </TopBarButton>
      </div>
      <div className="adventure-topbar-title">
        <div className="adventure-topbar-save-name">
          {session.save_name || '我的冒险'}
        </div>
        <div className="display-title adventure-topbar-module-name">
          {session.module_name || '未知模组'}
        </div>
      </div>
      <div className="adventure-topbar-actions right">
        <AudioControls />
        {onOpenMap && <TopBarButton label="地图" title="展开羊皮卷地城图" onClick={onOpenMap}>🗺 地图</TopBarButton>}
        {onFeedback && <TopBarButton label="反馈" title="提交回合反馈" tone="report-trigger" onClick={onFeedback}>⚑ 反馈</TopBarButton>}
        <TopBarButton
          label="Dialogue history"
          title="Review recent dialogue."
          tone="arcane"
          onClick={onShowHistory}
        >
          ☰ 对话历史
        </TopBarButton>
        <TopBarButton
          label="Open journal"
          title="Open the generated adventure journal."
          onClick={onOpenJournal}
        >
          ✎ 日志
        </TopBarButton>
        <TopBarButton
          label="Open rest menu"
          onClick={onOpenRest}
          disabled={sharedMutationDisabled}
          title={sharedMutationTitle || loadingTitle || '短休或长休'}
        >
          ☾ 休息
        </TopBarButton>
        {canPrepareSpells && (
          <TopBarButton
            label="Prepare spells"
            onClick={onOpenPrepare}
            disabled={personalMutationDisabled}
            title={syncTitle || loadingTitle || '准备法术'}
          >
            ✧ 备法
          </TopBarButton>
        )}
        {player && (
          <TopBarButton
            label="Open character sheet"
            title="Open your character sheet."
            onClick={onOpenCharacter}
          >
            ⚜ 角色
          </TopBarButton>
        )}
      </div>
    </header>
  )
}
