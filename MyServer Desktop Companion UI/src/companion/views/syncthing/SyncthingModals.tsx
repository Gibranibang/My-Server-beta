import { useEffect, useId, useState } from "react"
import { Copy, FolderOpen, X } from "lucide-react"
import QrCodeSvg from "../../share/QrCodeSvg"
import type {
  SyncthingDeviceItem,
  SyncthingNodeFolderItem,
  SyncthingVersioningType,
} from "../../types"
import { Button, Mono, Toggle, cx } from "../../ui"

function useEscapeClose(open: boolean, onClose: () => void) {
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [open, onClose])
}

export function ConfirmActionModal({
  open,
  title,
  description,
  confirmLabel,
  cancelLabel,
  danger = true,
  onConfirm,
  onClose,
}: {
  open: boolean
  title: string
  description: string
  confirmLabel: string
  cancelLabel: string
  danger?: boolean
  onConfirm: () => void
  onClose: () => void
}) {
  useEscapeClose(open, onClose)
  if (!open) return null
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="st-confirm-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-[320px] rounded-card border border-line bg-surface p-4 shadow-panel"
        onClick={(e) => e.stopPropagation()}
      >
        <h3 id="st-confirm-title" className="text-body font-bold text-ink">
          {title}
        </h3>
        <p className="mt-1.5 text-micro leading-relaxed text-ink-subtle">
          {description}
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <Button size="sm" variant="secondary" onClick={onClose}>
            {cancelLabel}
          </Button>
          <Button
            size="sm"
            variant={danger ? "danger" : "primary"}
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  )
}

export function QrDeviceIdModal({
  open,
  isId,
  localId,
  serverId,
  onCopy,
  onClose,
}: {
  open: boolean
  isId: boolean
  localId: string
  serverId: string
  onCopy: (text: string, label: string) => void
  onClose: () => void
}) {
  const [tab, setTab] = useState<"local" | "server">(localId ? "local" : "server")
  useEscapeClose(open, onClose)
  if (!open) return null
  const activeId = tab === "local" ? localId : serverId
  const activeLabel = tab === "local" ? (isId ? "Device ID Lokal" : "Local Device ID") : (isId ? "Device ID Server" : "Server Device ID")

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="st-qr-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-[320px] rounded-card border border-line bg-surface p-4 shadow-panel"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2">
          <h3 id="st-qr-title" className="text-body font-bold text-ink">
            {isId ? "QR Device ID" : "Device ID QR Code"}
          </h3>
          <button
            type="button"
            onClick={onClose}
            aria-label={isId ? "Tutup" : "Close"}
            className="cursor-pointer rounded-control p-1 text-ink-subtle hover:bg-surface-sunken hover:text-ink"
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>

        <div className="mt-2.5 grid grid-cols-2 gap-1.5" role="tablist">
          {(["local", "server"] as const).map((k) => (
            <button
              key={k}
              type="button"
              role="tab"
              aria-selected={tab === k}
              onClick={() => setTab(k)}
              className={cx(
                "cursor-pointer rounded-control border px-2 py-1 text-micro font-medium transition",
                tab === k
                  ? "border-transparent bg-brand font-semibold text-brand-ink"
                  : "border-line bg-surface-sunken text-ink-subtle hover:text-ink",
              )}
            >
              {k === "local" ? (isId ? "Lokal" : "Local") : "Server"}
            </button>
          ))}
        </div>

        <div className="mt-3 flex flex-col items-center gap-2.5">
          <QrCodeSvg
            url={activeId}
            ariaLabel={activeLabel}
            fallbackText={isId ? "Node offline" : "Node offline"}
          />
          <Mono className="w-full break-all rounded-control border border-line bg-surface-sunken p-2 text-center text-nano text-ink select-all">
            {activeId || (isId ? "Tidak tersedia (Node offline)" : "Unavailable (Node offline)")}
          </Mono>
          <Button
            size="sm"
            variant="secondary"
            icon={Copy}
            block
            disabled={!activeId}
            onClick={() => onCopy(activeId, activeLabel)}
          >
            {isId ? "Salin Device ID" : "Copy Device ID"}
          </Button>
        </div>
      </div>
    </div>
  )
}

export function AcceptPendingFolderModal({
  open,
  isId,
  nodeTab,
  folderId,
  folderLabel,
  deviceId,
  onPickLocalFolder,
  onSubmit,
  onClose,
}: {
  open: boolean
  isId: boolean
  nodeTab: "local" | "server"
  folderId: string
  folderLabel: string
  deviceId: string
  onPickLocalFolder: () => Promise<string>
  onSubmit: (data: { label: string; path: string; type: string }) => Promise<void>
  onClose: () => void
}) {
  const [label, setLabel] = useState(folderLabel || folderId)
  const [path, setPath] = useState(nodeTab === "server" ? `/DATA/Backups/${folderLabel || folderId}` : "")
  const [type, setType] = useState("sendreceive")
  const [saving, setSaving] = useState(false)
  const labelId = useId()
  const pathId = useId()
  const modeId = useId()

  useEffect(() => {
    if (open) {
      setLabel(folderLabel || folderId)
      setPath(nodeTab === "server" ? `/DATA/Backups/${folderLabel || folderId}` : "")
      setType("sendreceive")
    }
  }, [open, folderId, folderLabel, nodeTab])

  useEscapeClose(open, onClose)
  if (!open) return null

  const handleBrowse = async () => {
    const picked = await onPickLocalFolder()
    if (picked) setPath(picked)
  }

  const handleSave = async () => {
    if (!path.trim()) return
    setSaving(true)
    try {
      await onSubmit({ label: label.trim() || folderId, path: path.trim(), type })
      onClose()
    } finally {
      setSaving(false)
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="st-accept-folder-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-[330px] rounded-card border border-line bg-surface p-4 shadow-panel"
        onClick={(e) => e.stopPropagation()}
      >
        <h3 id="st-accept-folder-title" className="text-body font-bold text-ink">
          {isId ? "Terima Folder Masuk" : "Accept Shared Folder"}
        </h3>
        <p className="mt-1 text-nano text-ink-subtle">
          ID: <Mono>{folderId}</Mono> · {deviceId.slice(0, 7)}
        </p>

        <div className="mt-3 flex flex-col gap-2.5">
          <div>
            <label htmlFor={labelId} className="mb-1 block text-nano font-semibold text-ink-subtle">
              {isId ? "Nama Folder" : "Folder Label"}
            </label>
            <input
              id={labelId}
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
            />
          </div>

          <div>
            <label htmlFor={pathId} className="mb-1 block text-nano font-semibold text-ink-subtle">
              {isId ? "Jalur Folder Tujuan" : "Destination Path"}
            </label>
            <div className="flex gap-1.5">
              <input
                id={pathId}
                type="text"
                value={path}
                onChange={(e) => setPath(e.target.value)}
                placeholder={nodeTab === "local" ? "C:/Users/.../Folder" : "/DATA/Backups/Folder"}
                className="min-w-0 flex-1 rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
              />
              {nodeTab === "local" && (
                <Button
                  size="sm"
                  variant="secondary"
                  icon={FolderOpen}
                  onClick={() => void handleBrowse()}
                  aria-label={isId ? "Pilih folder tujuan" : "Browse destination folder"}
                />
              )}
            </div>
          </div>

          <div>
            <label htmlFor={modeId} className="mb-1 block text-nano font-semibold text-ink-subtle">
              {isId ? "Mode Sinkronisasi" : "Sync Mode"}
            </label>
            <select
              id={modeId}
              value={type}
              onChange={(e) => setType(e.target.value)}
              className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
            >
              <option value="sendreceive">{isId ? "2 Arah (Kirim & Terima)" : "Send & Receive (2-Way)"}</option>
              <option value="sendonly">{isId ? "Kirim Saja (Send Only)" : "Send Only"}</option>
              <option value="receiveonly">{isId ? "Terima Saja (Receive Only)" : "Receive Only"}</option>
            </select>
          </div>
        </div>

        <div className="mt-4 flex justify-end gap-2">
          <Button size="sm" variant="secondary" onClick={onClose}>
            {isId ? "Batal" : "Cancel"}
          </Button>
          <Button
            size="sm"
            variant="primary"
            state={saving ? "busy" : "idle"}
            disabled={!path.trim()}
            onClick={() => void handleSave()}
          >
            {isId ? "Terima & Simpan" : "Accept & Save"}
          </Button>
        </div>
      </div>
    </div>
  )
}

const IGNORE_PRESETS = ["node_modules", ".git", "*.tmp", "Thumbs.db", ".DS_Store"]

export function EditFolderModal({
  open,
  isId,
  folder,
  availableDevices,
  loadIgnores,
  onSave,
  onClose,
}: {
  open: boolean
  isId: boolean
  folder: SyncthingNodeFolderItem | null
  availableDevices: SyncthingDeviceItem[]
  loadIgnores: (folderId: string) => Promise<string[]>
  onSave: (data: {
    label: string
    type: string
    devices: string[]
    versioning: SyncthingVersioningType
    ignoreLines: string[]
    ignorePerms: boolean
    fsWatcherEnabled: boolean
    rescanIntervalS: number
    ignoreDelete: boolean
    minDiskFreePct: number
    order: string
  }) => Promise<void>
  onClose: () => void
}) {
  const [label, setLabel] = useState("")
  const [type, setType] = useState("sendreceive")
  const [selectedDevices, setSelectedDevices] = useState<string[]>([])
  const [versioning, setVersioning] = useState<SyncthingVersioningType>("none")
  const [ignorePerms, setIgnorePerms] = useState(true)
  const [fsWatcherEnabled, setFsWatcherEnabled] = useState(true)
  const [ignoreDelete, setIgnoreDelete] = useState(false)
  const [rescanIntervalS, setRescanIntervalS] = useState(3600)
  const [order, setOrder] = useState("random")
  const [minDiskFreePct, setMinDiskFreePct] = useState("1")
  const [ignoreText, setIgnoreText] = useState("")
  const [loadingIgnores, setLoadingIgnores] = useState(false)
  const [saving, setSaving] = useState(false)

  const labelId = useId()
  const modeId = useId()
  const verId = useId()
  const rescanId = useId()
  const orderId = useId()
  const minDiskId = useId()
  const ignoreId = useId()

  useEffect(() => {
    if (!open || !folder) return
    setLabel(folder.label || folder.id)
    setType(folder.type || "sendreceive")
    setSelectedDevices((folder.devices || []).map((d) => d.deviceID))
    const vt = (folder.versioning?.type || "").toLowerCase()
    setVersioning(vt === "trashcan" || vt === "simple" || vt === "staggered" ? vt : "none")
    setIgnorePerms(folder.ignorePerms ?? true)
    setFsWatcherEnabled(folder.fsWatcherEnabled ?? true)
    setIgnoreDelete(Boolean(folder.ignoreDelete))
    setRescanIntervalS(typeof folder.rescanIntervalS === "number" ? folder.rescanIntervalS : 3600)
    setOrder(folder.order || "random")
    const mdf = folder.minDiskFree?.value
    setMinDiskFreePct(typeof mdf === "number" ? String(mdf) : "1")
    setLoadingIgnores(true)
    void loadIgnores(folder.id)
      .then((lines) => setIgnoreText(lines.join("\n")))
      .catch(() => setIgnoreText(""))
      .finally(() => setLoadingIgnores(false))
  }, [open, folder, loadIgnores])

  useEscapeClose(open, onClose)
  if (!open || !folder) return null

  const toggleDev = (devId: string) => {
    setSelectedDevices((prev) =>
      prev.includes(devId) ? prev.filter((x) => x !== devId) : [...prev, devId],
    )
  }

  const appendPreset = (pattern: string) => {
    const lines = ignoreText.split(/\r?\n/).map((l) => l.trim()).filter(Boolean)
    if (!lines.includes(pattern)) {
      setIgnoreText([...lines, pattern].join("\n"))
    }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      const ignoreLines = ignoreText
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter(Boolean)
      await onSave({
        label: label.trim() || folder.id,
        type,
        devices: selectedDevices,
        versioning,
        ignoreLines,
        ignorePerms,
        fsWatcherEnabled,
        rescanIntervalS,
        ignoreDelete,
        minDiskFreePct: Math.max(0, Math.min(50, Number(minDiskFreePct) || 0)),
        order,
      })
      onClose()
    } finally {
      setSaving(false)
    }
  }

  const remoteDevs = availableDevices.filter((d) => !d.is_self)

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="st-edit-folder-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-3"
      onClick={onClose}
    >
      <div
        className="max-h-[85vh] w-full max-w-[340px] overflow-y-auto rounded-card border border-line bg-surface p-4 shadow-panel"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2">
          <h3 id="st-edit-folder-title" className="text-body font-bold text-ink">
            {isId ? "Edit Folder Sync" : "Edit Sync Folder"}
          </h3>
          <button
            type="button"
            onClick={onClose}
            aria-label={isId ? "Tutup" : "Close"}
            className="cursor-pointer rounded-control p-1 text-ink-subtle hover:bg-surface-sunken hover:text-ink"
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>

        <div className="mt-3 flex flex-col gap-3">
          <div>
            <label htmlFor={labelId} className="mb-1 block text-nano font-semibold text-ink-subtle">
              {isId ? "Nama Folder" : "Folder Label"}
            </label>
            <input
              id={labelId}
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
            />
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label htmlFor={modeId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "Mode Sinkronisasi" : "Sync Mode"}
              </label>
              <select
                id={modeId}
                value={type}
                onChange={(e) => setType(e.target.value)}
                className="w-full rounded-control border border-line bg-surface-sunken px-2 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
              >
                <option value="sendreceive">{isId ? "2 Arah" : "2-Way"}</option>
                <option value="sendonly">{isId ? "Kirim Saja" : "Send Only"}</option>
                <option value="receiveonly">{isId ? "Terima Saja" : "Receive Only"}</option>
              </select>
            </div>

            <div>
              <label htmlFor={verId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "File Versioning" : "File Versioning"}
              </label>
              <select
                id={verId}
                value={versioning}
                onChange={(e) => setVersioning(e.target.value as SyncthingVersioningType)}
                className="w-full rounded-control border border-line bg-surface-sunken px-2 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
              >
                <option value="none">{isId ? "Nonaktif" : "None"}</option>
                <option value="trashcan">{isId ? "Trash Can (30h)" : "Trash Can (30d)"}</option>
                <option value="simple">{isId ? "Simple (5 versi)" : "Simple (5 versions)"}</option>
                <option value="staggered">{isId ? "Staggered" : "Staggered"}</option>
              </select>
            </div>
          </div>

          {/* Shared Devices */}
          {remoteDevs.length > 0 && (
            <div>
              <span className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "Bagikan ke Perangkat" : "Share with Devices"}
              </span>
              <div className="flex flex-col gap-1 rounded-control border border-line bg-surface-sunken p-2">
                {remoteDevs.map((dev) => {
                  const checked = selectedDevices.includes(dev.deviceID)
                  return (
                    <label
                      key={dev.deviceID}
                      className="flex cursor-pointer items-center gap-2 text-micro text-ink"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleDev(dev.deviceID)}
                        className="accent-brand"
                      />
                      <span className="truncate">{dev.name || dev.deviceID.slice(0, 7)}</span>
                    </label>
                  )
                })}
              </div>
            </div>
          )}

          {/* Sync Behavior & Safety Options */}
          <div className="flex flex-col gap-2 rounded-control border border-line bg-surface-sunken p-2.5">
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0 flex-1">
                <span className="block text-micro font-medium text-ink">
                  {isId ? "Abaikan Izin Berkas (Ignore Permissions)" : "Ignore Permissions"}
                </span>
                <span className="block text-nano text-ink-subtle">
                  {isId ? "Disarankan untuk Windows / NAS lintas OS" : "Recommended for cross-OS Windows / NAS sync"}
                </span>
              </div>
              <Toggle
                label={isId ? "Abaikan izin berkas" : "Ignore permissions"}
                checked={ignorePerms}
                onChange={setIgnorePerms}
              />
            </div>

            <div className="h-px bg-line" />

            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0 flex-1">
                <span className="block text-micro font-medium text-ink">
                  {isId ? "Pantau Perubahan Real-Time (FS Watcher)" : "Watch for Changes (FS Watcher)"}
                </span>
                <span className="block text-nano text-ink-subtle">
                  {isId ? "Sinkronkan segera saat berkas berubah" : "Detect and sync file changes immediately"}
                </span>
              </div>
              <Toggle
                label={isId ? "Pantau perubahan otomatis" : "Watch for changes"}
                checked={fsWatcherEnabled}
                onChange={setFsWatcherEnabled}
              />
            </div>

            <div className="h-px bg-line" />

            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0 flex-1">
                <span className="block text-micro font-medium text-ink">
                  {isId ? "Abaikan Penghapusan (Ignore Deletes)" : "Ignore Deletes"}
                </span>
                <span className="block text-nano text-ink-subtle">
                  {isId ? "Berkas lokal tetap aman jika dihapus di remote" : "Keep local files when deleted on remote devices"}
                </span>
              </div>
              <Toggle
                label={isId ? "Abaikan penghapusan" : "Ignore deletes"}
                checked={ignoreDelete}
                onChange={setIgnoreDelete}
              />
            </div>
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div>
              <label htmlFor={rescanId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "Interval Pindai" : "Rescan"}
              </label>
              <select
                id={rescanId}
                value={String(rescanIntervalS)}
                onChange={(e) => setRescanIntervalS(Number(e.target.value))}
                className="w-full rounded-control border border-line bg-surface-sunken px-2 py-1.5 text-nano text-ink focus-visible:outline-2 focus-visible:outline-brand"
              >
                <option value="60">1m</option>
                <option value="300">5m</option>
                <option value="900">15m</option>
                <option value="3600">1h</option>
                <option value="21600">6h</option>
                <option value="86400">24h</option>
                <option value="0">{isId ? "Mati" : "Off"}</option>
              </select>
            </div>

            <div>
              <label htmlFor={orderId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "Urutan Tarik" : "Pull Order"}
              </label>
              <select
                id={orderId}
                value={order}
                onChange={(e) => setOrder(e.target.value)}
                className="w-full rounded-control border border-line bg-surface-sunken px-2 py-1.5 text-nano text-ink focus-visible:outline-2 focus-visible:outline-brand"
              >
                <option value="random">{isId ? "Acak" : "Random"}</option>
                <option value="newestFirst">{isId ? "Terbaru" : "Newest"}</option>
                <option value="oldestFirst">{isId ? "Terlama" : "Oldest"}</option>
                <option value="smallestFirst">{isId ? "Terkecil" : "Smallest"}</option>
                <option value="largestFirst">{isId ? "Terbesar" : "Largest"}</option>
                <option value="alphabetic">{isId ? "Alfabet" : "Alphabetic"}</option>
              </select>
            </div>

            <div>
              <label htmlFor={minDiskId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "Min Disk (%)" : "Min Disk (%)"}
              </label>
              <input
                id={minDiskId}
                type="number"
                min={0}
                max={50}
                value={minDiskFreePct}
                onChange={(e) => setMinDiskFreePct(e.target.value)}
                className="w-full rounded-control border border-line bg-surface-sunken px-2 py-1.5 font-mono text-nano text-ink focus-visible:outline-2 focus-visible:outline-brand"
              />
            </div>
          </div>

          {/* .stignore Patterns */}
          <div>
            <div className="mb-1 flex items-center justify-between">
              <label htmlFor={ignoreId} className="text-nano font-semibold text-ink-subtle">
                {isId ? "Pola Pengecualian (.stignore)" : "Ignore Patterns (.stignore)"}
              </label>
              {loadingIgnores && (
                <span className="text-nano text-ink-faint">{isId ? "Memuat..." : "Loading..."}</span>
              )}
            </div>
            <div className="mb-1.5 flex flex-wrap gap-1">
              {IGNORE_PRESETS.map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => appendPreset(p)}
                  className="cursor-pointer rounded-control border border-line bg-surface-sunken px-1.5 py-0.5 font-mono text-nano text-ink-muted hover:border-brand hover:text-ink"
                >
                  + {p}
                </button>
              ))}
            </div>
            <textarea
              id={ignoreId}
              rows={4}
              value={ignoreText}
              onChange={(e) => setIgnoreText(e.target.value)}
              placeholder={"node_modules\n.git\n*.tmp"}
              className="w-full rounded-control border border-line bg-surface-sunken p-2 font-mono text-nano text-ink focus-visible:outline-2 focus-visible:outline-brand"
            />
          </div>
        </div>

        <div className="mt-4 flex justify-end gap-2">
          <Button size="sm" variant="secondary" onClick={onClose}>
            {isId ? "Batal" : "Cancel"}
          </Button>
          <Button
            size="sm"
            variant="primary"
            state={saving ? "busy" : "idle"}
            onClick={() => void handleSave()}
          >
            {isId ? "Simpan Perubahan" : "Save Changes"}
          </Button>
        </div>
      </div>
    </div>
  )
}

export function EditDeviceModal({
  open,
  isId,
  device,
  onSave,
  onClose,
}: {
  open: boolean
  isId: boolean
  device: SyncthingDeviceItem | null
  onSave: (data: {
    name: string
    paused: boolean
    autoAcceptFolders: boolean
    introducer: boolean
    compression: string
    maxRecvKbps: number
    maxSendKbps: number
    addresses: string[]
  }) => Promise<void>
  onClose: () => void
}) {
  const [name, setName] = useState("")
  const [paused, setPaused] = useState(false)
  const [autoAcceptFolders, setAutoAcceptFolders] = useState(false)
  const [introducer, setIntroducer] = useState(false)
  const [compression, setCompression] = useState("metadata")
  const [maxRecvKbps, setMaxRecvKbps] = useState("0")
  const [maxSendKbps, setMaxSendKbps] = useState("0")
  const [addresses, setAddresses] = useState("dynamic")
  const [saving, setSaving] = useState(false)

  const nameId = useId()
  const compId = useId()
  const recvId = useId()
  const sendId = useId()
  const addrId = useId()

  useEffect(() => {
    if (!open || !device) return
    setName(device.name || "")
    setPaused(Boolean(device.paused))
    setAutoAcceptFolders(Boolean(device.autoAcceptFolders))
    setIntroducer(Boolean(device.introducer))
    setCompression(device.compression || "metadata")
    setMaxRecvKbps(String(device.maxRecvKbps ?? 0))
    setMaxSendKbps(String(device.maxSendKbps ?? 0))
    setAddresses((device.addresses && device.addresses.length ? device.addresses : ["dynamic"]).join(", "))
  }, [open, device])

  useEscapeClose(open, onClose)
  if (!open || !device) return null

  const handleSave = async () => {
    setSaving(true)
    try {
      const addrList = addresses
        .split(",")
        .map((a) => a.trim())
        .filter(Boolean)
      await onSave({
        name: name.trim() || device.name || device.deviceID.slice(0, 7),
        paused,
        autoAcceptFolders,
        introducer,
        compression,
        maxRecvKbps: Math.max(0, Number(maxRecvKbps) || 0),
        maxSendKbps: Math.max(0, Number(maxSendKbps) || 0),
        addresses: addrList.length ? addrList : ["dynamic"],
      })
      onClose()
    } finally {
      setSaving(false)
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="st-edit-device-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-3"
      onClick={onClose}
    >
      <div
        className="max-h-[85vh] w-full max-w-[340px] overflow-y-auto rounded-card border border-line bg-surface p-4 shadow-panel"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2">
          <h3 id="st-edit-device-title" className="text-body font-bold text-ink">
            {isId ? "Pengaturan Perangkat" : "Device Settings"}
          </h3>
          <button
            type="button"
            onClick={onClose}
            aria-label={isId ? "Tutup" : "Close"}
            className="cursor-pointer rounded-control p-1 text-ink-subtle hover:bg-surface-sunken hover:text-ink"
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>

        <Mono className="mt-1 block truncate text-nano text-ink-subtle">
          {device.deviceID}
        </Mono>

        <div className="mt-3 flex flex-col gap-3">
          <div>
            <label htmlFor={nameId} className="mb-1 block text-nano font-semibold text-ink-subtle">
              {isId ? "Nama Perangkat" : "Device Name"}
            </label>
            <input
              id={nameId}
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
            />
          </div>

          <div className="flex flex-col gap-2 rounded-control border border-line bg-surface-sunken p-2.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-micro font-medium text-ink">
                {isId ? "Jeda Perangkat (Pause)" : "Pause Device"}
              </span>
              <Toggle
                label={isId ? "Jeda perangkat" : "Pause device"}
                checked={paused}
                onChange={setPaused}
              />
            </div>
            <div className="h-px bg-line" />
            <div className="flex items-center justify-between gap-2">
              <span className="text-micro font-medium text-ink">
                {isId ? "Auto-Accept Folder" : "Auto-Accept Folders"}
              </span>
              <Toggle
                label={isId ? "Auto-accept folder" : "Auto-accept folders"}
                checked={autoAcceptFolders}
                onChange={setAutoAcceptFolders}
              />
            </div>
            <div className="h-px bg-line" />
            <div className="flex items-center justify-between gap-2">
              <span className="text-micro font-medium text-ink">
                {isId ? "Introducer" : "Introducer"}
              </span>
              <Toggle
                label="Introducer"
                checked={introducer}
                onChange={setIntroducer}
              />
            </div>
          </div>

          <div>
            <label htmlFor={compId} className="mb-1 block text-nano font-semibold text-ink-subtle">
              {isId ? "Kompresi Transfer" : "Transfer Compression"}
            </label>
            <select
              id={compId}
              value={compression}
              onChange={(e) => setCompression(e.target.value)}
              className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
            >
              <option value="metadata">{isId ? "Metadata Saja (Disarankan)" : "Metadata Only (Recommended)"}</option>
              <option value="always">{isId ? "Semua Data" : "All Data"}</option>
              <option value="never">{isId ? "Nonaktif" : "Off"}</option>
            </select>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label htmlFor={recvId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "Batas Unduh (KB/s)" : "Max Download (KB/s)"}
              </label>
              <input
                id={recvId}
                type="number"
                min={0}
                value={maxRecvKbps}
                onChange={(e) => setMaxRecvKbps(e.target.value)}
                placeholder="0 = unlimited"
                className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
              />
            </div>
            <div>
              <label htmlFor={sendId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                {isId ? "Batas Unggah (KB/s)" : "Max Upload (KB/s)"}
              </label>
              <input
                id={sendId}
                type="number"
                min={0}
                value={maxSendKbps}
                onChange={(e) => setMaxSendKbps(e.target.value)}
                placeholder="0 = unlimited"
                className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
              />
            </div>
          </div>

          <div>
            <label htmlFor={addrId} className="mb-1 block text-nano font-semibold text-ink-subtle">
              {isId ? "Alamat Koneksi (pisahkan koma)" : "Addresses (comma-separated)"}
            </label>
            <input
              id={addrId}
              type="text"
              value={addresses}
              onChange={(e) => setAddresses(e.target.value)}
              placeholder="dynamic"
              className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
            />
          </div>
        </div>

        <div className="mt-4 flex justify-end gap-2">
          <Button size="sm" variant="secondary" onClick={onClose}>
            {isId ? "Batal" : "Cancel"}
          </Button>
          <Button
            size="sm"
            variant="primary"
            state={saving ? "busy" : "idle"}
            onClick={() => void handleSave()}
          >
            {isId ? "Simpan" : "Save"}
          </Button>
        </div>
      </div>
    </div>
  )
}
