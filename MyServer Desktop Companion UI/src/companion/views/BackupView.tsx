import { useCallback, useEffect, useId, useMemo, useState } from "react"
import {
  ArrowDown,
  ArrowUp,
  Check,
  Copy,
  FolderOpen,
  FolderPlus,
  FolderSync,
  Laptop,
  Pause,
  Pencil,
  Play,
  Plus,
  Power,
  QrCode,
  RefreshCw,
  Server,
  Settings,
  Trash2,
  UserPlus,
  X,
} from "lucide-react"
import { FooterStatus, TrayChip } from "../FlyoutShell"
import { getCompanionApi } from "../api"
import { getTranslation } from "../i18n"
import { errorText, useCompanion, useNotice } from "../store"
import type {
  SyncthingDeviceItem,
  SyncthingFullStatus,
  SyncthingNodeFolderItem,
  SyncthingVersioningType,
} from "../types"
import { Button, Card, Chip, Mono, Toggle, cx } from "../ui"
import { ViewBody, type ViewProps } from "./shared"
import SyncthingFolderCard from "./syncthing/SyncthingFolderCard"
import {
  AcceptPendingFolderModal,
  ConfirmActionModal,
  EditDeviceModal,
  EditFolderModal,
  QrDeviceIdModal,
} from "./syncthing/SyncthingModals"

interface PendingFolderEntry {
  folderId: string
  label: string
  deviceId: string
  deviceName: string
}

function extractPendingFolders(
  raw: Record<string, any> | undefined,
  devices: SyncthingDeviceItem[],
): PendingFolderEntry[] {
  if (!raw || typeof raw !== "object") return []
  const devNameById = new Map(devices.map((d) => [d.deviceID, d.name || d.deviceID.slice(0, 7)]))
  const items: PendingFolderEntry[] = []
  for (const [folderId, info] of Object.entries(raw)) {
    const offeredBy = info && typeof info === "object" ? info.offeredBy : null
    if (offeredBy && typeof offeredBy === "object") {
      for (const [deviceId, offer] of Object.entries(offeredBy as Record<string, any>)) {
        items.push({
          folderId,
          label: String(offer?.label || folderId),
          deviceId,
          deviceName: devNameById.get(deviceId) || deviceId.slice(0, 7),
        })
      }
    }
  }
  return items
}

export default function BackupView({ go }: ViewProps) {
  const api = getCompanionApi()
  const { settings } = useCompanion()
  const { notify } = useNotice()
  const t = getTranslation(settings?.language)
  const isId = settings?.language === "id"

  const [fullStatus, setFullStatus] = useState<SyncthingFullStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [nodeTab, setNodeTab] = useState<"local" | "server">("local")
  const [pairingBusy, setPairingBusy] = useState(false)
  const [daemonBusy, setDaemonBusy] = useState(false)
  const [rescanBusyId, setRescanBusyId] = useState<string | null>(null)
  const [globalBusy, setGlobalBusy] = useState(false)

  // Modals
  const [qrOpen, setQrOpen] = useState(false)
  const [editFolder, setEditFolder] = useState<SyncthingNodeFolderItem | null>(null)
  const [editDevice, setEditDevice] = useState<SyncthingDeviceItem | null>(null)
  const [deviceBusyId, setDeviceBusyId] = useState<string | null>(null)
  const [acceptFolderTarget, setAcceptFolderTarget] = useState<PendingFolderEntry | null>(null)
  const [confirmState, setConfirmState] = useState<{
    open: boolean
    title: string
    description: string
    confirmLabel: string
    onConfirm: () => void
  } | null>(null)

  // Create Folder Modal
  const [createOpen, setCreateOpen] = useState(false)
  const [newPath, setNewPath] = useState("")
  const [newLabel, setNewLabel] = useState("")
  const [newServerPath, setNewServerPath] = useState("")
  const [newMode, setNewMode] = useState<"sendreceive" | "sendonly" | "receiveonly">("sendreceive")
  const [creating, setCreating] = useState(false)

  // Add Device Modal
  const [addDevOpen, setAddDevOpen] = useState(false)
  const [newDevId, setNewDevId] = useState("")
  const [newDevName, setNewDevName] = useState("")
  const [addingDev, setAddingDev] = useState(false)

  const newPathId = useId()
  const newLabelId = useId()
  const newSrvPathId = useId()
  const newModeId = useId()
  const newDevIdInput = useId()
  const newDevNameInput = useId()

  const refreshStatus = useCallback(async () => {
    try {
      const st = await api.getSyncthingFullStatus()
      if (st) setFullStatus(st)
    } catch {
      // silent background fallback
    } finally {
      setLoading(false)
    }
  }, [api])

  // Visibility-aware polling (pauses when document is hidden)
  useEffect(() => {
    void refreshStatus()
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return
      void refreshStatus()
    }, 3000)
    const onVis = () => {
      if (!document.hidden) void refreshStatus()
    }
    document.addEventListener("visibilitychange", onVis)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener("visibilitychange", onVis)
    }
  }, [refreshStatus])

  // Escape handler for Create Folder & Add Device modals
  useEffect(() => {
    if (!createOpen && !addDevOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setCreateOpen(false)
        setAddDevOpen(false)
      }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [createOpen, addDevOpen])

  const locNode = fullStatus?.local
  const srvNode = fullStatus?.server
  const daemon = fullStatus?.daemon
  const isPaired = Boolean(fullStatus?.paired)
  const locId = locNode?.device_id || ""
  const srvId = srvNode?.device_id || ""

  const activeNode = nodeTab === "local" ? locNode : srvNode
  const activeOnline = Boolean(activeNode?.online)
  const activeFolders = (activeNode?.folders || []) as SyncthingNodeFolderItem[]
  const activeDevices = (activeNode?.devices || []).filter((d) => !d.is_self)
  const activePendingDevices = Object.entries(activeNode?.pending_devices || {})
  const activePendingFolders = useMemo(
    () => extractPendingFolders(activeNode?.pending_folders, activeNode?.devices || []),
    [activeNode],
  )

  const locPendingCount =
    Object.keys(locNode?.pending_devices || {}).length +
    extractPendingFolders(locNode?.pending_folders, locNode?.devices || []).length
  const srvPendingCount =
    Object.keys(srvNode?.pending_devices || {}).length +
    extractPendingFolders(srvNode?.pending_folders, srvNode?.devices || []).length

  const syncMetrics = locNode?.metrics?.active ? locNode.metrics : srvNode?.metrics
  const upSpeed = syncMetrics?.out_speed || "0 B/s"
  const downSpeed = syncMetrics?.in_speed || "0 B/s"

  const copyText = (text: string, label: string) => {
    if (!text) return
    navigator.clipboard?.writeText(text).catch(() => undefined)
    notify(isId ? `${label} disalin.` : `${label} copied.`, "neutral")
  }

  const handlePair = async () => {
    setPairingBusy(true)
    try {
      const res = await api.pairLaptopAndServer()
      if (res?.success) {
        notify(isId ? "Lokal dan Server berhasil dipasangkan." : "Local and Server paired.", "success")
        await refreshStatus()
      } else {
        notify(res?.error || (isId ? "Gagal memasangkan perangkat." : "Failed to pair devices."), "warning")
      }
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setPairingBusy(false)
    }
  }

  const handleStartDaemon = async () => {
    setDaemonBusy(true)
    try {
      await api.toggleLocalSyncthingDaemon("start")
      notify(isId ? "Daemon Syncthing lokal dijalankan." : "Local Syncthing daemon started.", "success")
      await refreshStatus()
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setDaemonBusy(false)
    }
  }

  const handlePickLocalFolder = async (): Promise<string> => {
    try {
      const res = await api.chooseFolder(isId ? "Pilih folder lokal" : "Select local folder")
      return res?.path ? res.path.replace(/\\/g, "/") : ""
    } catch {
      return ""
    }
  }

  const handleBrowseCreateFolder = async () => {
    const picked = await handlePickLocalFolder()
    if (!picked) return
    setNewPath(picked)
    const parts = picked.split("/").filter(Boolean)
    const folderName = parts[parts.length - 1] || "Folder"
    if (!newLabel.trim()) setNewLabel(folderName)
    if (!newServerPath.trim()) setNewServerPath(`/DATA/Backups/${folderName}`)
  }

  const handleCreateFolder = async () => {
    if (!newPath.trim()) return
    setCreating(true)
    try {
      const res = await api.createSyncTask({
        folder_path: newPath.trim(),
        task_label: newLabel.trim() || newPath.trim().split("/").pop() || "Sync Folder",
        server_path: newServerPath.trim(),
        sync_mode: newMode,
      })
      if (res?.success) {
        notify(isId ? "Folder sinkronisasi ditambahkan." : "Sync folder added.", "success")
        setCreateOpen(false)
        setNewPath("")
        setNewLabel("")
        setNewServerPath("")
        await refreshStatus()
      } else {
        notify(res?.error || (isId ? "Gagal menambahkan folder." : "Failed to add folder."), "danger")
      }
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setCreating(false)
    }
  }

  const handleAddDevice = async () => {
    if (!newDevId.trim()) return
    setAddingDev(true)
    try {
      const res = await api.addSyncthingDevice(newDevId.trim(), newDevName.trim(), nodeTab)
      if (res?.success) {
        notify(isId ? "Perangkat ditambahkan (auto-accept mati)." : "Device added (auto-accept off).", "success")
        setAddDevOpen(false)
        setNewDevId("")
        setNewDevName("")
        await refreshStatus()
      } else {
        notify(res?.error || (isId ? "Format Device ID tidak valid." : "Invalid Device ID format."), "danger")
      }
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setAddingDev(false)
    }
  }

  const handleResolvePendingDevice = async (deviceId: string, action: "accept" | "reject", name?: string) => {
    try {
      await api.resolvePendingDevice(deviceId, action, nodeTab, name)
      notify(
        action === "accept"
          ? (isId ? "Perangkat diterima." : "Device accepted.")
          : (isId ? "Permintaan perangkat ditolak." : "Device request dismissed."),
        action === "accept" ? "success" : "neutral",
      )
      await refreshStatus()
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    }
  }

  const handleRescanAll = async () => {
    setGlobalBusy(true)
    try {
      await api.rescanTask()
      notify(isId ? "Memindai ulang semua folder." : "Rescanning all folders.", "info")
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setGlobalBusy(false)
    }
  }

  const pauseAllSync = async () => {
    const folderIds = Array.from(
      new Set(
        [...(locNode?.folders || []), ...(srvNode?.folders || [])]
          .map((f) => f.id)
          .filter(Boolean),
      ),
    )
    for (const folderId of folderIds) {
      await api.setTaskPaused(folderId, true)
    }
  }

  const resumeAllSync = async () => {
    const folderIds = Array.from(
      new Set(
        [...(locNode?.folders || []), ...(srvNode?.folders || [])]
          .map((f) => f.id)
          .filter(Boolean),
      ),
    )
    for (const folderId of folderIds) {
      await api.setTaskPaused(folderId, false)
    }
  }

  const handlePauseAll = async (pause: boolean) => {
    setGlobalBusy(true)
    try {
      if (pause) {
        await pauseAllSync()
      } else {
        await resumeAllSync()
      }
      notify(
        pause
          ? (isId ? "Semua sinkronisasi dijeda." : "All sync paused.")
          : (isId ? "Semua sinkronisasi dilanjutkan." : "All sync resumed."),
        "neutral",
      )
      await refreshStatus()
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setGlobalBusy(false)
    }
  }

  return (
    <>
      <ViewBody className="space-y-3 pb-6">
        {/* Compact Node Status & Throughput Header */}
        <Card className="flex flex-col gap-2.5 p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span className="flex items-center gap-1.5 text-micro font-semibold text-ink">
                <span
                  className={cx(
                    "size-2 rounded-full",
                    locNode?.online ? "bg-success" : "bg-ink-faint",
                  )}
                  aria-hidden="true"
                />
                {isId ? "Lokal" : "Local"}
              </span>
              <span className="text-nano text-ink-faint" aria-hidden="true">↔</span>
              <span className="flex items-center gap-1.5 text-micro font-semibold text-ink">
                <span
                  className={cx(
                    "size-2 rounded-full",
                    srvNode?.online ? "bg-success" : "bg-ink-faint",
                  )}
                  aria-hidden="true"
                />
                Server
              </span>
              {isPaired ? (
                <Chip tone="success" size="sm">
                  {isId ? "Terhubung" : "Paired"}
                </Chip>
              ) : locNode?.online && srvNode?.online ? (
                <Button
                  size="sm"
                  variant="primary"
                  icon={FolderSync}
                  state={pairingBusy ? "busy" : "idle"}
                  onClick={() => void handlePair()}
                  className="h-6 px-2 text-nano"
                >
                  {isId ? "Pasangkan" : "Pair"}
                </Button>
              ) : null}
            </div>

            <div className="flex shrink-0 items-center gap-1">
              <button
                type="button"
                data-testid="st-open-qr"
                onClick={() => setQrOpen(true)}
                aria-label={isId ? "Tampilkan QR Device ID" : "Show Device ID QR code"}
                title={isId ? "QR Device ID" : "Device ID QR"}
                className="cursor-pointer rounded-control border border-line bg-surface-sunken p-1.5 text-ink-subtle transition hover:text-ink"
              >
                <QrCode className="size-3.5" aria-hidden="true" />
              </button>
              <button
                type="button"
                data-testid="st-open-settings"
                onClick={() => go("backup_settings")}
                aria-label={isId ? "Pengaturan teknis Syncthing" : "Syncthing technical settings"}
                title={isId ? "Pengaturan Syncthing" : "Syncthing Settings"}
                className="cursor-pointer rounded-control border border-line bg-surface-sunken p-1.5 text-ink-subtle transition hover:text-ink"
              >
                <Settings className="size-3.5" aria-hidden="true" />
              </button>
            </div>
          </div>

          <div className="flex items-center justify-between border-t border-line pt-2 text-nano text-ink-subtle">
            <div className="flex items-center gap-3">
              <span className="flex items-center gap-1">
                <ArrowUp className="size-3 text-info" aria-hidden="true" />
                <Mono className="font-semibold text-ink">{upSpeed}</Mono>
              </span>
              <span className="flex items-center gap-1">
                <ArrowDown className="size-3 text-success" aria-hidden="true" />
                <Mono className="font-semibold text-ink">{downSpeed}</Mono>
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <Button
                size="sm"
                variant="secondary"
                icon={FolderPlus}
                onClick={() => setCreateOpen(true)}
                className="h-6 px-2 text-nano"
              >
                {isId ? "Tambah Folder" : "Add Folder"}
              </Button>
            </div>
          </div>
        </Card>

        {/* Segmented Local | Server Tabs */}
        <div
          role="tablist"
          aria-label={isId ? "Pilih node Syncthing" : "Select Syncthing node"}
          className="grid grid-cols-2 gap-1.5 rounded-tile border border-line bg-surface-sunken p-1"
        >
          <button
            type="button"
            role="tab"
            data-testid="st-tab-local"
            aria-selected={nodeTab === "local"}
            onClick={() => setNodeTab("local")}
            className={cx(
              "flex cursor-pointer items-center justify-center gap-1.5 rounded-control px-2.5 py-1.5 text-micro font-medium transition",
              nodeTab === "local"
                ? "bg-brand font-semibold text-brand-ink shadow-xs"
                : "text-ink-subtle hover:text-ink",
            )}
          >
            <Laptop className="size-3.5 shrink-0" aria-hidden="true" />
            <span>{isId ? "Lokal" : "Local"}</span>
            <span className="text-nano opacity-80">({(locNode?.folders || []).length})</span>
            {locPendingCount > 0 && (
              <span className="rounded-full bg-warning px-1.5 text-[10px] font-bold text-black">
                {locPendingCount}
              </span>
            )}
          </button>

          <button
            type="button"
            role="tab"
            data-testid="st-tab-server"
            aria-selected={nodeTab === "server"}
            onClick={() => setNodeTab("server")}
            className={cx(
              "flex cursor-pointer items-center justify-center gap-1.5 rounded-control px-2.5 py-1.5 text-micro font-medium transition",
              nodeTab === "server"
                ? "bg-brand font-semibold text-brand-ink shadow-xs"
                : "text-ink-subtle hover:text-ink",
            )}
          >
            <Server className="size-3.5 shrink-0" aria-hidden="true" />
            <span>Server</span>
            <span className="text-nano opacity-80">({(srvNode?.folders || []).length})</span>
            {srvPendingCount > 0 && (
              <span className="rounded-full bg-warning px-1.5 text-[10px] font-bold text-black">
                {srvPendingCount}
              </span>
            )}
          </button>
        </div>

        {/* Loading / Offline States */}
        {loading ? (
          <Card className="p-4 text-center text-micro text-ink-subtle">
            {isId ? "Memuat status Syncthing..." : "Loading Syncthing status..."}
          </Card>
        ) : !activeOnline ? (
          <Card className="flex flex-col items-center gap-2.5 p-4 text-center">
            <p className="text-label font-semibold text-ink">
              {nodeTab === "local"
                ? (isId ? "Syncthing lokal sedang berhenti" : "Local Syncthing is stopped")
                : (isId ? "Syncthing server tidak terhubung" : "Server Syncthing is offline")}
            </p>
            <p className="text-micro text-ink-subtle">
              {nodeTab === "local"
                ? (isId
                  ? "Jalankan daemon lokal untuk mengelola folder dan perangkat pada PC ini."
                  : "Start the local daemon to manage folders and devices on this PC.")
                : (isId
                  ? "Periksa rute LAN/WAN dan REST API Key di Pengaturan Syncthing."
                  : "Check the LAN/WAN route and REST API Key in Syncthing Settings.")}
            </p>
            {nodeTab === "local" ? (
              <Button
                size="sm"
                variant="primary"
                icon={Power}
                state={daemonBusy ? "busy" : "idle"}
                onClick={() => void handleStartDaemon()}
              >
                {daemon?.running
                  ? (isId ? "Muat Ulang Status" : "Refresh Status")
                  : (isId ? "Jalankan Daemon Lokal" : "Start Local Daemon")}
              </Button>
            ) : (
              <Button
                size="sm"
                variant="primary"
                icon={Settings}
                onClick={() => go("backup_settings")}
              >
                {isId ? "Buka Pengaturan Syncthing" : "Open Syncthing Settings"}
              </Button>
            )}
          </Card>
        ) : (
          <>
            {/* Pending Devices & Pending Folders */}
            {(activePendingDevices.length > 0 || activePendingFolders.length > 0) && (
              <Card className="flex flex-col gap-2 border-warning-line bg-warning-soft/40 p-3">
                <span className="text-micro font-semibold text-warning-ink">
                  {isId ? "Permintaan Menunggu Persetujuan" : "Pending Approvals"}
                </span>

                {activePendingDevices.map(([devId, info]) => (
                  <div
                    key={devId}
                    className="flex items-center justify-between gap-2 rounded-control border border-line bg-surface p-2"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-micro font-semibold text-ink">
                        {info?.name || devId.slice(0, 7)}
                      </p>
                      <Mono className="block truncate text-nano text-ink-subtle">
                        {devId.slice(0, 14)} · {info?.address || ""}
                      </Mono>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        size="sm"
                        variant="primary"
                        icon={Check}
                        onClick={() => void handleResolvePendingDevice(devId, "accept", info?.name)}
                        className="h-6 px-2 text-nano"
                      >
                        {isId ? "Terima" : "Accept"}
                      </Button>
                      <Button
                        size="sm"
                        variant="soft"
                        icon={X}
                        onClick={() => void handleResolvePendingDevice(devId, "reject")}
                        aria-label={isId ? "Tolak perangkat" : "Dismiss device"}
                        className="h-6 px-1.5 text-nano"
                      />
                    </div>
                  </div>
                ))}

                {activePendingFolders.map((pf) => (
                  <div
                    key={`${pf.folderId}-${pf.deviceId}`}
                    data-testid={`st-pending-folder-${pf.folderId}`}
                    className="flex items-center justify-between gap-2 rounded-control border border-line bg-surface p-2"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-micro font-semibold text-ink">
                        {pf.label}
                      </p>
                      <p className="truncate text-nano text-ink-subtle">
                        {isId ? "Dari" : "From"}: {pf.deviceName} · <Mono>{pf.folderId}</Mono>
                      </p>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        size="sm"
                        variant="primary"
                        onClick={() => setAcceptFolderTarget(pf)}
                        className="h-6 px-2 text-nano"
                      >
                        {isId ? "Pilih Lokasi" : "Choose Path"}
                      </Button>
                      <Button
                        size="sm"
                        variant="soft"
                        icon={X}
                        onClick={() =>
                          void api.dismissSyncthingPendingFolder?.(pf.folderId, pf.deviceId, nodeTab)
                            .then(() => refreshStatus())
                            .catch((e) => notify(errorText(e, settings?.language), "danger"))
                        }
                        aria-label={isId ? "Tolak folder" : "Dismiss folder"}
                        className="h-6 px-1.5 text-nano"
                      />
                    </div>
                  </div>
                ))}
              </Card>
            )}

            {/* Folders List */}
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between px-0.5">
                <span className="text-micro font-semibold text-ink-muted">
                  {isId ? "Folder Sinkronisasi" : "Sync Folders"} ({activeFolders.length})
                </span>
                <div className="flex items-center gap-1">
                  <Button
                    size="sm"
                    variant="soft"
                    icon={RefreshCw}
                    state={globalBusy ? "busy" : "idle"}
                    onClick={() => void handleRescanAll()}
                    className="h-6 px-2 text-nano"
                  >
                    {isId ? "Pindai Semua" : "Rescan All"}
                  </Button>
                </div>
              </div>

              {activeFolders.length === 0 ? (
                <Card className="flex flex-col items-center gap-2 p-4 text-center">
                  <p className="text-micro font-medium text-ink">
                    {isId ? "Belum ada folder sinkronisasi di node ini." : "No sync folders on this node yet."}
                  </p>
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={Plus}
                    onClick={() => setCreateOpen(true)}
                  >
                    {isId ? "Tambah Folder Baru" : "Add Sync Folder"}
                  </Button>
                </Card>
              ) : (
                activeFolders.map((folder) => (
                  <SyncthingFolderCard
                    key={folder.id}
                    folder={folder}
                    nodeTab={nodeTab}
                    isId={isId}
                    busy={rescanBusyId === folder.id}
                    onOpenFolder={
                      nodeTab === "local" && folder.path
                        ? () => void api.openTaskFolder(folder.path || "").catch((e) => notify(errorText(e), "danger"))
                        : undefined
                    }
                    onRescan={() => {
                      setRescanBusyId(folder.id)
                      void api.rescanTask(folder.id)
                        .then(() => notify(isId ? "Memindai ulang folder." : "Rescanning folder.", "info"))
                        .catch((e) => notify(errorText(e, settings?.language), "danger"))
                        .finally(() => setRescanBusyId(null))
                    }}
                    onTogglePause={() => {
                      const nextPaused = !folder.paused
                      void api.updateSyncthingFolder?.({
                        target: nodeTab,
                        folder_id: folder.id,
                        paused: nextPaused,
                      })
                        .then(() => {
                          notify(
                            nextPaused
                              ? (isId ? "Folder dijeda." : "Folder paused.")
                              : (isId ? "Folder dilanjutkan." : "Folder resumed."),
                            "neutral",
                          )
                          return refreshStatus()
                        })
                        .catch((e) => notify(errorText(e, settings?.language), "danger"))
                    }}
                    onEdit={() => setEditFolder(folder)}
                    onRemove={() =>
                      setConfirmState({
                        open: true,
                        title: isId ? "Hapus folder sinkronisasi?" : "Remove sync folder?",
                        description: isId
                          ? `Folder "${folder.label || folder.id}" akan dihapus dari Syncthing. Berkas lokal di disk tidak akan dihapus.`
                          : `Folder "${folder.label || folder.id}" will be removed from Syncthing. Local files on disk will not be deleted.`,
                        confirmLabel: isId ? "Hapus" : "Remove",
                        onConfirm: () => {
                          setConfirmState(null)
                          void api.deleteSyncTask(folder.id)
                            .then(() => {
                              notify(isId ? "Folder dihapus dari Syncthing." : "Folder removed from Syncthing.", "neutral")
                              return refreshStatus()
                            })
                            .catch((e) => notify(errorText(e, settings?.language), "danger"))
                        },
                      })
                    }
                    onOverride={() =>
                      void api.overrideSyncthingFolder?.(folder.id, nodeTab)
                        .then(() => {
                          notify(isId ? "Perubahan lokal dikirim untuk menimpa remote." : "Local state sent to override remote.", "info")
                          return refreshStatus()
                        })
                        .catch((e) => notify(errorText(e, settings?.language), "danger"))
                    }
                    onRevert={() =>
                      void api.revertSyncthingFolder?.(folder.id, nodeTab)
                        .then(() => {
                          notify(isId ? "Perubahan lokal dikembalikan sesuai remote." : "Local changes reverted.", "info")
                          return refreshStatus()
                        })
                        .catch((e) => notify(errorText(e, settings?.language), "danger"))
                    }
                  />
                ))
              )}
            </div>

            {/* Paired Devices List */}
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between px-0.5">
                <span className="text-micro font-semibold text-ink-muted">
                  {isId ? "Perangkat Terhubung" : "Connected Devices"} ({activeDevices.length})
                </span>
                <Button
                  size="sm"
                  variant="soft"
                  icon={UserPlus}
                  onClick={() => setAddDevOpen(true)}
                  className="h-6 px-2 text-nano"
                >
                  {isId ? "Tambah" : "Add"}
                </Button>
              </div>

              {activeDevices.length === 0 ? (
                <Card className="p-3 text-center text-micro text-ink-subtle">
                  {isId ? "Belum ada perangkat lain yang dipasangkan." : "No remote devices paired yet."}
                </Card>
              ) : (
                <div className="flex flex-col gap-2">
                  {activeDevices.map((dev) => {
                    const isDevPaused = Boolean(dev.paused)
                    const devBusy = deviceBusyId === dev.deviceID
                    return (
                      <Card key={dev.deviceID} className="flex flex-col gap-2 p-3">
                        <div className="flex items-center justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-1.5">
                              <span
                                className={cx(
                                  "size-2 shrink-0 rounded-full",
                                  isDevPaused ? "bg-warning" : dev.connected ? "bg-success" : "bg-ink-faint",
                                )}
                                aria-hidden="true"
                              />
                              <span className="truncate text-label font-semibold text-ink">
                                {dev.name || dev.deviceID.slice(0, 7)}
                              </span>
                            </div>
                            <Mono className="block truncate text-nano text-ink-subtle">
                              {dev.deviceID.slice(0, 14)} {dev.address ? `· ${dev.address}` : ""}
                            </Mono>
                          </div>
                          <Chip
                            tone={isDevPaused ? "warning" : dev.connected ? "success" : "neutral"}
                            size="sm"
                            className="shrink-0"
                          >
                            {isDevPaused
                              ? (isId ? "Dijeda" : "Paused")
                              : dev.connected
                                ? (isId ? "Terhubung" : "Connected")
                                : "Offline"}
                          </Chip>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5 border-t border-line pt-2">
                          <Button
                            size="sm"
                            variant="secondary"
                            icon={isDevPaused ? Play : Pause}
                            state={devBusy ? "busy" : "idle"}
                            onClick={() => {
                              const nextPaused = !isDevPaused
                              setDeviceBusyId(dev.deviceID)
                              void api.setDevicePaused(dev.deviceID, nextPaused, nodeTab)
                                .then((res) => {
                                  if (res && res.success === false) {
                                    notify(isId ? "Gagal mengubah status jeda perangkat." : "Failed to update device pause state.", "danger")
                                  } else {
                                    notify(
                                      nextPaused
                                        ? (isId ? "Perangkat dijeda." : "Device paused.")
                                        : (isId ? "Perangkat dilanjutkan." : "Device resumed."),
                                      "neutral",
                                    )
                                  }
                                  return refreshStatus()
                                })
                                .catch((e) => notify(errorText(e, settings?.language), "danger"))
                                .finally(() => setDeviceBusyId(null))
                            }}
                            className="h-7 px-2 text-nano"
                            aria-label={
                              isDevPaused
                                ? (isId ? `Lanjutkan perangkat ${dev.name}` : `Resume device ${dev.name}`)
                                : (isId ? `Jeda perangkat ${dev.name}` : `Pause device ${dev.name}`)
                            }
                          >
                            {isDevPaused ? (isId ? "Lanjut" : "Resume") : (isId ? "Jeda" : "Pause")}
                          </Button>
                          <Button
                            size="sm"
                            variant="secondary"
                            icon={Pencil}
                            onClick={() => setEditDevice(dev)}
                            className="h-7 px-2 text-nano"
                            aria-label={isId ? `Edit perangkat ${dev.name}` : `Edit device ${dev.name}`}
                          >
                            {isId ? "Edit" : "Edit"}
                          </Button>
                          <Button
                            size="sm"
                            variant="secondary"
                            icon={Copy}
                            onClick={() => copyText(dev.deviceID, dev.name || "Device ID")}
                            className="h-7 px-2 text-nano"
                            aria-label={isId ? `Salin ID ${dev.name}` : `Copy ID for ${dev.name}`}
                          >
                            {isId ? "ID" : "ID"}
                          </Button>
                          <Button
                            size="sm"
                            variant="soft"
                            icon={Trash2}
                            onClick={() =>
                              setConfirmState({
                                open: true,
                                title: isId ? "Hapus perangkat?" : "Remove device?",
                                description: isId
                                  ? `Perangkat "${dev.name || dev.deviceID.slice(0, 7)}" akan diputuskan dari node ini.`
                                  : `Device "${dev.name || dev.deviceID.slice(0, 7)}" will be disconnected from this node.`,
                                confirmLabel: isId ? "Hapus" : "Remove",
                                onConfirm: () => {
                                  setConfirmState(null)
                                  void api.removeSyncthingDevice(dev.deviceID, nodeTab)
                                    .then(() => {
                                      notify(isId ? "Perangkat dihapus." : "Device removed.", "neutral")
                                      return refreshStatus()
                                    })
                                    .catch((e) => notify(errorText(e, settings?.language), "danger"))
                                },
                              })
                            }
                            aria-label={isId ? `Hapus perangkat ${dev.name}` : `Remove device ${dev.name}`}
                            className="ml-auto h-7 px-2 text-nano text-danger-ink hover:bg-danger-soft"
                          />
                        </div>

                        <div className="flex items-center justify-between gap-2 border-t border-line pt-2">
                          <span className="text-nano text-ink-subtle">
                            {isId ? "Terima folder otomatis (Auto-Accept)" : "Auto-accept shared folders"}
                          </span>
                          <Toggle
                            label={`Auto-accept folders for ${dev.name || dev.deviceID}`}
                            checked={Boolean(dev.autoAcceptFolders)}
                            onChange={(next) => {
                              void api.setSyncthingDeviceAutoAccept?.(dev.deviceID, next, nodeTab)
                                .then(() => {
                                  notify(
                                    next
                                      ? (isId ? "Auto-accept diaktifkan untuk perangkat ini." : "Auto-accept enabled for this device.")
                                      : (isId ? "Auto-accept dimatikan untuk perangkat ini." : "Auto-accept disabled for this device."),
                                    "neutral",
                                  )
                                  return refreshStatus()
                                })
                                .catch((e) => notify(errorText(e, settings?.language), "danger"))
                            }}
                          />
                        </div>
                      </Card>
                    )
                  })}
                </div>
              )}
            </div>
          </>
        )}
      </ViewBody>

      <FooterStatus
        showNoticePill={false}
        title="Syncthing"
        chips={
          <>
            <TrayChip
              icon={Pause}
              title={isId ? "Jeda semua sinkronisasi" : "Pause all sync"}
              onClick={() => void handlePauseAll(true)}
            >
              {isId ? "Jeda" : "Pause"}
            </TrayChip>
            <TrayChip
              icon={Play}
              title={isId ? "Lanjutkan semua sinkronisasi" : "Resume all sync"}
              onClick={() => void handlePauseAll(false)}
            >
              {isId ? "Lanjut" : "Resume"}
            </TrayChip>
            <TrayChip
              icon={Settings}
              title={isId ? "Pengaturan teknis Syncthing" : "Syncthing technical settings"}
              onClick={() => go("backup_settings")}
            >
              {isId ? "Teknis" : "Settings"}
            </TrayChip>
          </>
        }
      />

      {/* QR Code Modal */}
      <QrDeviceIdModal
        open={qrOpen}
        isId={isId}
        localId={locId}
        serverId={srvId}
        onCopy={copyText}
        onClose={() => setQrOpen(false)}
      />

      {/* Accept Pending Folder Modal */}
      <AcceptPendingFolderModal
        open={Boolean(acceptFolderTarget)}
        isId={isId}
        nodeTab={nodeTab}
        folderId={acceptFolderTarget?.folderId || ""}
        folderLabel={acceptFolderTarget?.label || ""}
        deviceId={acceptFolderTarget?.deviceId || ""}
        onPickLocalFolder={handlePickLocalFolder}
        onSubmit={async ({ label, path, type }) => {
          if (!acceptFolderTarget) return
          const res = await api.acceptSyncthingPendingFolder?.({
            target: nodeTab,
            folder_id: acceptFolderTarget.folderId,
            device_id: acceptFolderTarget.deviceId,
            label,
            path,
            type,
          })
          if (res?.success) {
            notify(isId ? "Folder diterima dan mulai disinkronkan." : "Folder accepted and syncing.", "success")
            await refreshStatus()
          } else {
            notify(res?.error || (isId ? "Gagal menerima folder." : "Failed to accept folder."), "danger")
          }
        }}
        onClose={() => setAcceptFolderTarget(null)}
      />

      {/* Edit Folder Modal */}
      <EditFolderModal
        open={Boolean(editFolder)}
        isId={isId}
        folder={editFolder}
        availableDevices={activeNode?.devices || []}
        loadIgnores={async (fid) => {
          const res = await api.getSyncthingFolderIgnores?.(fid, nodeTab)
          return res?.lines || []
        }}
        onSave={async ({
          label,
          type,
          devices,
          versioning,
          ignoreLines,
          ignorePerms,
          fsWatcherEnabled,
          rescanIntervalS,
          ignoreDelete,
          minDiskFreePct,
          order,
        }) => {
          if (!editFolder) return
          await api.updateSyncthingFolder?.({
            target: nodeTab,
            folder_id: editFolder.id,
            label,
            type,
            devices,
            versioning: versioning as SyncthingVersioningType,
            ignore_perms: ignorePerms,
            fs_watcher_enabled: fsWatcherEnabled,
            rescan_interval_s: rescanIntervalS,
            ignore_delete: ignoreDelete,
            min_disk_free_pct: minDiskFreePct,
            order,
          })
          await api.setSyncthingFolderIgnores?.(editFolder.id, ignoreLines, nodeTab)
          notify(isId ? "Pengaturan folder tersimpan." : "Folder settings saved.", "success")
          await refreshStatus()
        }}
        onClose={() => setEditFolder(null)}
      />

      {/* Edit Device Modal */}
      <EditDeviceModal
        open={Boolean(editDevice)}
        isId={isId}
        device={editDevice}
        onSave={async ({
          name,
          paused,
          autoAcceptFolders,
          introducer,
          compression,
          maxRecvKbps,
          maxSendKbps,
          addresses,
        }) => {
          if (!editDevice) return
          await api.updateSyncthingDevice?.({
            target: nodeTab,
            device_id: editDevice.deviceID,
            name,
            paused,
            auto_accept: autoAcceptFolders,
            introducer,
            compression,
            max_recv_kbps: maxRecvKbps,
            max_send_kbps: maxSendKbps,
            addresses,
          })
          notify(isId ? "Pengaturan perangkat tersimpan." : "Device settings saved.", "success")
          await refreshStatus()
        }}
        onClose={() => setEditDevice(null)}
      />

      {/* In-App Confirm Modal */}
      <ConfirmActionModal
        open={Boolean(confirmState?.open)}
        title={confirmState?.title || ""}
        description={confirmState?.description || ""}
        confirmLabel={confirmState?.confirmLabel || (isId ? "Konfirmasi" : "Confirm")}
        cancelLabel={isId ? "Batal" : "Cancel"}
        onConfirm={() => confirmState?.onConfirm()}
        onClose={() => setConfirmState(null)}
      />

      {/* Create Sync Folder Modal */}
      {createOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="st-create-folder-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={() => setCreateOpen(false)}
        >
          <div
            className="w-full max-w-[330px] rounded-card border border-line bg-surface p-4 shadow-panel"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 id="st-create-folder-title" className="text-body font-bold text-ink">
              {isId ? "Tambah Folder Sinkronisasi" : "Add Sync Folder"}
            </h3>
            <div className="mt-3 flex flex-col gap-2.5">
              <div>
                <label htmlFor={newPathId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                  {isId ? "Folder Lokal" : "Local Folder"}
                </label>
                <div className="flex gap-1.5">
                  <input
                    id={newPathId}
                    type="text"
                    value={newPath}
                    onChange={(e) => setNewPath(e.target.value)}
                    placeholder="C:/Users/.../Documents"
                    className="min-w-0 flex-1 rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={FolderOpen}
                    onClick={() => void handleBrowseCreateFolder()}
                    aria-label={isId ? "Pilih folder lokal" : "Browse local folder"}
                  />
                </div>
              </div>
              <div>
                <label htmlFor={newLabelId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                  {isId ? "Nama Folder" : "Folder Label"}
                </label>
                <input
                  id={newLabelId}
                  type="text"
                  value={newLabel}
                  onChange={(e) => setNewLabel(e.target.value)}
                  placeholder={isId ? "Dokumen Kerja" : "Work Documents"}
                  className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                />
              </div>
              <div>
                <label htmlFor={newSrvPathId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                  {isId ? "Jalur Target di Server (Opsional)" : "Server Target Path (Optional)"}
                </label>
                <input
                  id={newSrvPathId}
                  type="text"
                  value={newServerPath}
                  onChange={(e) => setNewServerPath(e.target.value)}
                  placeholder="/DATA/Backups/Documents"
                  className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                />
              </div>
              <div>
                <label htmlFor={newModeId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                  {isId ? "Mode Sinkronisasi" : "Sync Mode"}
                </label>
                <select
                  id={newModeId}
                  value={newMode}
                  onChange={(e) => setNewMode(e.target.value as "sendreceive" | "sendonly" | "receiveonly")}
                  className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                >
                  <option value="sendreceive">{isId ? "2 Arah (Kirim & Terima)" : "2-Way (Send & Receive)"}</option>
                  <option value="sendonly">{isId ? "Kirim Saja (Send Only)" : "Send Only"}</option>
                  <option value="receiveonly">{isId ? "Terima Saja (Receive Only)" : "Receive Only"}</option>
                </select>
              </div>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <Button size="sm" variant="secondary" onClick={() => setCreateOpen(false)}>
                {isId ? "Batal" : "Cancel"}
              </Button>
              <Button
                size="sm"
                variant="primary"
                state={creating ? "busy" : "idle"}
                disabled={!newPath.trim()}
                onClick={() => void handleCreateFolder()}
              >
                {isId ? "Simpan" : "Save"}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Add Device Modal */}
      {addDevOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="st-add-dev-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={() => setAddDevOpen(false)}
        >
          <div
            className="w-full max-w-[330px] rounded-card border border-line bg-surface p-4 shadow-panel"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 id="st-add-dev-title" className="text-body font-bold text-ink">
              {isId ? "Tambah Perangkat Syncthing" : "Add Syncthing Device"}
            </h3>
            <div className="mt-3 flex flex-col gap-2.5">
              <div>
                <label htmlFor={newDevIdInput} className="mb-1 block text-nano font-semibold text-ink-subtle">
                  Device ID
                </label>
                <input
                  id={newDevIdInput}
                  type="text"
                  value={newDevId}
                  onChange={(e) => setNewDevId(e.target.value)}
                  placeholder="XXXXXXX-XXXXXXX-..."
                  className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                />
              </div>
              <div>
                <label htmlFor={newDevNameInput} className="mb-1 block text-nano font-semibold text-ink-subtle">
                  {isId ? "Nama Perangkat" : "Device Name"}
                </label>
                <input
                  id={newDevNameInput}
                  type="text"
                  value={newDevName}
                  onChange={(e) => setNewDevName(e.target.value)}
                  placeholder={isId ? "Laptop Kantor" : "Office Laptop"}
                  className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                />
              </div>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <Button size="sm" variant="secondary" onClick={() => setAddDevOpen(false)}>
                {isId ? "Batal" : "Cancel"}
              </Button>
              <Button
                size="sm"
                variant="primary"
                state={addingDev ? "busy" : "idle"}
                disabled={!newDevId.trim()}
                onClick={() => void handleAddDevice()}
              >
                {isId ? "Tambahkan" : "Add Device"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
