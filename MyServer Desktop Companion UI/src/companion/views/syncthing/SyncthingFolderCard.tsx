import {
  AlertTriangle,
  FolderOpen,
  Pause,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Trash2,
  Upload,
} from "lucide-react"
import type { SyncthingNodeFolderItem } from "../../types"
import { Button, Chip, Mono, cx } from "../../ui"

export interface SyncthingFolderCardProps {
  folder: SyncthingNodeFolderItem
  nodeTab: "local" | "server"
  isId: boolean
  busy?: boolean
  onOpenFolder?: () => void
  onRescan: () => void
  onTogglePause: () => void
  onEdit: () => void
  onRemove: () => void
  onOverride?: () => void
  onRevert?: () => void
}

function getModeLabel(type: string | undefined, isId: boolean): string {
  switch (type) {
    case "sendonly":
      return isId ? "Kirim Saja" : "Send Only"
    case "receiveonly":
      return isId ? "Terima Saja" : "Receive Only"
    default:
      return isId ? "2 Arah" : "2-Way"
  }
}

function getVersioningLabel(versioning: { type?: string } | undefined, isId: boolean): string | null {
  const vt = (versioning?.type || "").toLowerCase()
  if (!vt) return null
  if (vt === "trashcan") return isId ? "Trash Can" : "Trash Can"
  if (vt === "simple") return isId ? "Simple" : "Simple"
  if (vt === "staggered") return isId ? "Staggered" : "Staggered"
  return vt
}

export default function SyncthingFolderCard({
  folder,
  nodeTab,
  isId,
  busy = false,
  onOpenFolder,
  onRescan,
  onTogglePause,
  onEdit,
  onRemove,
  onOverride,
  onRevert,
}: SyncthingFolderCardProps) {
  const title = folder.label || folder.id
  const isPaused = Boolean(folder.paused)
  const hasError = Boolean(folder.error) || (folder.pullErrors ?? 0) > 0
  const hasReceiveOnlyDiff = folder.type === "receiveonly" && (folder.receiveOnlyTotalItems ?? 0) > 0
  const hasOutOfSync = (folder.needFiles ?? 0) > 0 || folder.state === "outofsync"
  const isSyncing = !isPaused && (folder.state === "syncing" || folder.state === "scanning" || folder.state === "sync-preparing")
  const pct = typeof folder.percentage === "number" ? folder.percentage : 100
  const versioningLabel = getVersioningLabel(folder.versioning, isId)

  let statusText = isId ? "Tersinkron" : "Synced"
  let statusTone: "success" | "info" | "warning" | "danger" | "neutral" = "success"
  if (isPaused) {
    statusText = isId ? "Dijeda" : "Paused"
    statusTone = "neutral"
  } else if (hasError) {
    statusText = isId ? "Error" : "Error"
    statusTone = "danger"
  } else if (isSyncing) {
    statusText = `${isId ? "Sinkronisasi" : "Syncing"} ${pct}%`
    statusTone = "info"
  } else if (hasOutOfSync || hasReceiveOnlyDiff) {
    statusText = isId ? "Tidak Sinkron" : "Out of Sync"
    statusTone = "warning"
  }

  return (
    <div
      data-testid={`st-folder-card-${folder.id}`}
      className="flex flex-col gap-2 rounded-tile border border-line bg-surface p-3"
    >
      {/* Row 1: Full-width folder name + compact status */}
      <div className="flex items-center justify-between gap-2">
        <span
          className="min-w-0 flex-1 truncate text-label font-semibold text-ink"
          title={title}
        >
          {title}
        </span>
        <Chip tone={statusTone} size="sm" className="shrink-0">
          {statusText}
        </Chip>
      </div>

      {/* Row 2: Path + mode tag + versioning indicator */}
      <div className="flex flex-col gap-1">
        <div className="flex items-center justify-between gap-2">
          <Mono
            className="min-w-0 flex-1 truncate text-micro text-ink-subtle"
            title={folder.path || ""}
          >
            {folder.path || folder.id}
          </Mono>
          <div className="flex shrink-0 flex-wrap items-center justify-end gap-1">
            <span className="rounded-control border border-line bg-surface-sunken px-1.5 py-0.5 text-nano font-medium text-ink-muted">
              {getModeLabel(folder.type, isId)}
            </span>
            {versioningLabel && (
              <span className="rounded-control bg-info-soft px-1.5 py-0.5 text-nano font-medium text-info-ink">
                {versioningLabel}
              </span>
            )}
            {folder.ignoreDelete && (
              <span className="rounded-control bg-warning-soft px-1.5 py-0.5 text-nano font-medium text-warning-ink">
                {isId ? "No Delete" : "No Delete"}
              </span>
            )}
            {folder.ignorePerms === false && (
              <span className="rounded-control border border-line bg-surface-sunken px-1.5 py-0.5 text-nano font-medium text-ink-subtle">
                {isId ? "Sync Perms" : "Sync Perms"}
              </span>
            )}
          </div>
        </div>

        {/* Error / Out-of-Sync / Receive-Only Alert Strip */}
        {(hasError || hasReceiveOnlyDiff || (folder.type === "sendonly" && hasOutOfSync)) && (
          <div
            className={cx(
              "mt-1 flex items-center justify-between gap-2 rounded-control border px-2.5 py-1.5",
              hasError
                ? "border-danger-line bg-danger-soft text-danger-ink"
                : "border-warning-line bg-warning-soft text-warning-ink",
            )}
          >
            <div className="flex min-w-0 items-center gap-1.5 text-nano font-medium">
              <AlertTriangle className="size-3.5 shrink-0" aria-hidden="true" />
              <span className="truncate">
                {folder.error
                  ? folder.error
                  : (folder.pullErrors ?? 0) > 0
                    ? (isId ? `${folder.pullErrors} berkas gagal disinkronkan` : `${folder.pullErrors} item(s) failed to sync`)
                    : hasReceiveOnlyDiff
                      ? (isId ? `${folder.receiveOnlyTotalItems} perubahan lokal terdeteksi` : `${folder.receiveOnlyTotalItems} local change(s) detected`)
                      : (isId ? `${folder.needFiles} berkas belum sinkron` : `${folder.needFiles} item(s) out of sync`)}
              </span>
            </div>
            {folder.type === "sendonly" && onOverride && (
              <Button
                size="sm"
                variant="secondary"
                icon={Upload}
                onClick={onOverride}
                className="h-6 shrink-0 px-2 text-nano"
              >
                {isId ? "Timpa" : "Override"}
              </Button>
            )}
            {folder.type === "receiveonly" && hasReceiveOnlyDiff && onRevert && (
              <Button
                size="sm"
                variant="secondary"
                icon={RotateCcw}
                onClick={onRevert}
                className="h-6 shrink-0 px-2 text-nano"
              >
                {isId ? "Kembalikan" : "Revert"}
              </Button>
            )}
          </div>
        )}
      </div>

      {/* Row 3: Action Toolbar */}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-line pt-2">
        {nodeTab === "local" && onOpenFolder && (
          <Button
            size="sm"
            variant="secondary"
            icon={FolderOpen}
            onClick={onOpenFolder}
            className="h-7 px-2 text-nano"
            aria-label={isId ? `Buka folder ${title}` : `Open folder ${title}`}
          >
            {isId ? "Buka" : "Open"}
          </Button>
        )}
        <Button
          size="sm"
          variant="secondary"
          icon={RefreshCw}
          state={busy ? "busy" : "idle"}
          onClick={onRescan}
          className="h-7 px-2 text-nano"
          aria-label={isId ? `Pindai ulang ${title}` : `Rescan ${title}`}
        >
          {isId ? "Pindai" : "Rescan"}
        </Button>
        <Button
          size="sm"
          variant="secondary"
          icon={isPaused ? Play : Pause}
          onClick={onTogglePause}
          className="h-7 px-2 text-nano"
          aria-label={isPaused ? (isId ? `Lanjutkan ${title}` : `Resume ${title}`) : (isId ? `Jeda ${title}` : `Pause ${title}`)}
        >
          {isPaused ? (isId ? "Lanjut" : "Resume") : (isId ? "Jeda" : "Pause")}
        </Button>
        <Button
          size="sm"
          variant="secondary"
          icon={Pencil}
          onClick={onEdit}
          className="h-7 px-2 text-nano"
          aria-label={isId ? `Edit folder ${title}` : `Edit folder ${title}`}
        >
          {isId ? "Edit" : "Edit"}
        </Button>
        <Button
          size="sm"
          variant="soft"
          icon={Trash2}
          onClick={onRemove}
          className="ml-auto h-7 px-2 text-nano text-danger-ink hover:bg-danger-soft"
          aria-label={isId ? `Hapus folder ${title}` : `Remove folder ${title}`}
        />
      </div>
    </div>
  )
}
