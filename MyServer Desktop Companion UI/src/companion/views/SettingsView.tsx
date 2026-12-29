import { useId, useState, useEffect, useRef } from "react"
import {
  AppWindow,
  Archive,
  ArchiveRestore,
  Check,
  ClipboardCopy,
  Download,
  Eraser,
  ExternalLink,
  FileArchive,
  FileText,
  Folder,
  FolderOpen,
  HardDrive,
  Info,
  Languages,
  LoaderCircle,
  Lock,
  Network,
  PanelTopOpen,
  RefreshCw,
  Rocket,
  RotateCcw,
  Share2,
  ShieldCheck,
  Sparkles,
  type LucideIcon,
} from "lucide-react"
import { FooterStatus, TrayChip } from "../FlyoutShell"
import { getCompanionApi, type UpdateInfo } from "../api"
import { errorText, useAsyncAction, useCompanion, useNotice } from "../store"
import {
  AccordionSection,
  Button,
  Card,
  Chip,
  IconBadge,
  Mono,
  Toggle,
  cx,
} from "../ui"
import type { Settings, ServerDetails, Tone } from "../types"
import { ViewBody } from "./shared"
import { APP_VERSION, APP_CHANNEL } from "../version"
import { getTranslation, type I18N } from "../i18n"

type TranslationKey = keyof (typeof I18N)["en"]
type AsyncState = "idle" | "busy" | "done"

function ActionRow({
  icon: Icon,
  tone = "neutral",
  title,
  tag,
  caption,
  busyCaption,
  doneCaption,
  state = "idle",
  onClick,
}: {
  icon: LucideIcon
  tone?: Tone
  title: string
  tag?: string
  caption: string
  busyCaption?: string
  doneCaption?: string
  state?: AsyncState
  onClick: () => void
}) {
  const isBusy = state === "busy"
  const isDone = state === "done"
  const subtext = isBusy && busyCaption ? busyCaption : isDone && doneCaption ? doneCaption : caption
  return (
    <button
      type="button"
      disabled={isBusy}
      aria-busy={isBusy || undefined}
      onClick={onClick}
      className="flex w-full items-center gap-2.5 rounded-control px-2 py-2 text-left transition-colors duration-150 hover:bg-surface-sunken disabled:opacity-60 cursor-pointer outline-none focus-visible:ring-2 focus-visible:ring-info/45"
    >
      <IconBadge
        icon={isBusy ? LoaderCircle : isDone ? Check : Icon}
        tone={isDone ? "success" : tone}
        size="sm"
        className={isBusy ? "[&_svg]:animate-spin" : undefined}
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5">
          <span className="truncate text-label font-semibold text-ink">{title}</span>
          {tag && (
            <span className="shrink-0 rounded-full bg-surface-muted px-1.5 py-0.5 font-mono text-nano font-medium text-ink-subtle">
              {tag}
            </span>
          )}
        </div>
        <span className="block truncate text-micro text-ink-subtle">{subtext}</span>
      </div>
    </button>
  )
}

function SettingToggleRow({
  icon: Icon,
  label,
  caption,
  settingKey,
}: {
  icon: LucideIcon
  label: string
  caption?: string
  settingKey: keyof Settings
}) {
  const { settings, setSetting } = useCompanion()
  const { notify } = useNotice()
  const id = useId()
  const on = Boolean(settings[settingKey])

  return (
    <div className="flex items-center gap-2.5 px-3 py-2 transition-colors duration-150 hover:bg-surface-sunken">
      <Icon
        className="size-4 shrink-0 text-ink-subtle"
        strokeWidth={2}
        aria-hidden
      />
      <label htmlFor={id} className="min-w-0 flex-1 cursor-pointer">
        <span className="block text-label font-medium text-ink">
          {label}
        </span>
        {caption && (
          <span className="block text-micro text-ink-subtle">
            {caption}
          </span>
        )}
      </label>
      <Toggle
        id={id}
        label={label}
        checked={on}
        onChange={(next) =>
          void setSetting(settingKey, next).catch((e) =>
            notify(errorText(e), "danger"),
          )
        }
      />
    </div>
  )
}

export default function SettingsView() {
  const api = getCompanionApi()
  const { settings, setSetting, resetSettings, openWizard } = useCompanion()
  const { notify } = useNotice()
  const [trustedSenderDraft, setTrustedSenderDraft] = useState("")
  const addTrustedSenderDraft = async () => {
    const clean = trustedSenderDraft.trim().replace(/^@+/, "").toLowerCase()
    if (!clean) return
    const cur = Array.isArray(settings.trustedShareSenders) ? settings.trustedShareSenders : []
    if (!cur.includes(clean)) {
      await setSetting("trustedShareSenders", [...cur, clean])
      notify(isId ? `@${clean} ditambahkan ke selalu terima.` : `Added @${clean} to always accept.`, "success")
    }
    setTrustedSenderDraft("")
  }
  const [updateState, runUpdate] = useAsyncAction(api.checkForUpdate)
  const [checkingUpdate, setCheckingUpdate] = useState(false)
  const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(() => {
    if (typeof window !== "undefined" && window.location.search.includes("mock_update=1")) {
      const slug = settings?.useBetaUpdates ? "Gibranibang/My-Server-beta" : "Gibranibang/My-Server-Stable"
      return {
        upToDate: false,
        version: APP_VERSION,
        channel: settings?.useBetaUpdates ? "beta" : "stable",
        repoSlug: slug,
        htmlUrl: `https://github.com/${slug}/releases/latest`,
        downloadUrl: `https://github.com/${slug}/releases/latest`
      }
    }
    return null
  })
  const [installingUpdate, setInstallingUpdate] = useState(false)
  const [downloadProgress, setDownloadProgress] = useState("")
  const [downloadPercent, setDownloadPercent] = useState<number | null>(null)
  const updateMountedRef = useRef(true)
  useEffect(() => {
    updateMountedRef.current = true
    return () => {
      updateMountedRef.current = false
    }
  }, [])
  const [zipUpdateState, setZipUpdateState] = useState<"idle" | "busy" | "done">("idle")
  const [backupState, setBackupState] = useState<AsyncState>("idle")
  const [restoreState, setRestoreState] = useState<AsyncState>("idle")
  const [restoreConfirmOpen, setRestoreConfirmOpen] = useState(false)
  const [cacheBusy, setCacheBusy] = useState(false)
  const [copyLogBusy, setCopyLogBusy] = useState(false)
  const [saveLogBusy, setSaveLogBusy] = useState(false)
  const [changeLogBusy, setChangeLogBusy] = useState(false)
  const [logDirInfo, setLogDirInfo] = useState<{ logDirectory: string; defaultDirectory: string; isCustom: boolean }>({
    logDirectory: "",
    defaultDirectory: "",
    isCustom: false,
  })
  const [details, setDetails] = useState<ServerDetails | null>(null)
  const explorerCtxId = useId()
  const explorerHotkeyId = useId()
  const betaUpdatesId = useId()
  const [contextMenuBusy, setContextMenuBusy] = useState(false)
  const [contextMenuChecked, setContextMenuChecked] = useState(
    Boolean(settings.explorerContextMenuEnabled),
  )
  const [explorerHotkeyBusy, setExplorerHotkeyBusy] = useState(false)
  const [explorerHotkeyChecked, setExplorerHotkeyChecked] = useState(
    settings.explorerHotkeyEnabled ?? true,
  )

  useEffect(() => {
    setContextMenuChecked(Boolean(settings.explorerContextMenuEnabled))
  }, [settings.explorerContextMenuEnabled])

  useEffect(() => {
    setExplorerHotkeyChecked(settings.explorerHotkeyEnabled ?? true)
  }, [settings.explorerHotkeyEnabled])

  const t = getTranslation(settings?.language)
  const isId = settings?.language === "id"
  const activeVersion = APP_VERSION
  const useBetaUpdates = settings?.useBetaUpdates ?? true
  const activeRepoSlug = useBetaUpdates ? "Gibranibang/My-Server-beta" : "Gibranibang/My-Server-Stable"
  const activeChannel = useBetaUpdates ? t("channel_beta", "Beta") : t("channel_stable", "Stable")

  const handleToggleExplorerContextMenu = async (next: boolean) => {
    if (contextMenuBusy) return
    const prev = contextMenuChecked
    setContextMenuBusy(true)
    setContextMenuChecked(next)
    try {
      const res = await getCompanionApi().setExplorerContextMenuEnabled(next)
      if (res?.success === false) {
        throw new Error(res.error || "Registry error")
      }
      const settled = res?.enabled !== undefined ? Boolean(res.enabled) : next
      setContextMenuChecked(settled)
      void setSetting("explorerContextMenuEnabled", settled).catch(() => undefined)
      notify(
        t(settled ? "explorer_ctx_enabled_toast" : "explorer_ctx_disabled_toast"),
        "success",
      )
    } catch (err) {
      setContextMenuChecked(prev)
      notify(
        t("explorer_ctx_error_toast").replace(
          "{error}",
          errorText(err, settings?.language),
        ),
        "danger",
      )
    } finally {
      setContextMenuBusy(false)
    }
  }

  const handleToggleExplorerHotkey = async (next: boolean) => {
    if (explorerHotkeyBusy) return
    const prev = explorerHotkeyChecked
    setExplorerHotkeyBusy(true)
    setExplorerHotkeyChecked(next)
    try {
      const res = await getCompanionApi().setExplorerHotkeyEnabled(next)
      if (res?.success === false) {
        throw new Error(res.error || "Hotkey error")
      }
      const settled = res?.enabled !== undefined ? Boolean(res.enabled) : next
      setExplorerHotkeyChecked(settled)
      void setSetting("explorerHotkeyEnabled", settled).catch(() => undefined)
      notify(
        t(settled ? "xfer_hotkey_enabled_toast" : "xfer_hotkey_disabled_toast"),
        "success",
      )
    } catch (err) {
      setExplorerHotkeyChecked(prev)
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setExplorerHotkeyBusy(false)
    }
  }

  useEffect(() => {
    api.getLogDirectory?.().then((info) => {
      if (info) setLogDirInfo(info)
    }).catch(() => {})
    api.getServerDetails().then((d) => {
      setDetails(d)
    }).catch(() => {})
  }, [api])



  const handleCheckUpdate = async () => {
    setCheckingUpdate(true)
    try {
      const info = await api.checkForUpdate()
      const parseVer = (v: string) => {
        const parts = (v || "").match(/\d+/g)
        return parts ? parts.map(Number) : [0, 0, 0]
      }
      const remote = parseVer(info.version)
      const current = parseVer(activeVersion)
      const isActuallyNewer =
        remote[0] > current[0] ||
        (remote[0] === current[0] && remote[1] > current[1]) ||
        (remote[0] === current[0] && remote[1] === current[1] && remote[2] > current[2])

      const effectiveInfo: UpdateInfo = {
        ...info,
        upToDate: !isActuallyNewer ? true : Boolean(info.upToDate)
      }
      setUpdateInfo(effectiveInfo)
      if (effectiveInfo.checkFailed || (effectiveInfo.upToDate && effectiveInfo.warning)) {
        notify(
          effectiveInfo.warning ||
            (isId ? "Gagal memeriksa pembaruan dari GitHub." : "Failed to check for updates from GitHub."),
          "danger"
        )
      } else if (effectiveInfo.upToDate) {
        notify(
          isId
            ? `MyServer v${activeVersion} sudah menggunakan versi terbaru!`
            : `MyServer v${activeVersion} is already up to date!`,
          "neutral"
        )
      } else {
        notify(
          isId
            ? `Pembaruan Tersedia: MyServer v${effectiveInfo.version}!`
            : `Update Available: MyServer v${effectiveInfo.version}!`,
          "info"
        )
      }
    } catch (err) {
      notify(errorText(err), "danger")
    } finally {
      setCheckingUpdate(false)
    }
  }

  const formatUpdateProgressLabel = (st: {
    state?: string
    downloadedBytes?: number
    totalBytes?: number
    percent?: number
    speedBps?: number
    etaSeconds?: number | null
  }) => {
    const state = st.state || "downloading"
    if (state === "resolving") return isId ? "Menghubungkan CDN GitHub..." : "Connecting to GitHub CDN..."
    if (state === "verifying" || state === "launching") return isId ? "Memverifikasi & menyiapkan installer..." : "Verifying & launching installer..."
    const pct = typeof st.percent === "number" ? Math.min(100, Math.max(0, st.percent)) : 0
    const dlMb = ((st.downloadedBytes || 0) / (1024 * 1024)).toFixed(1)
    const totMb = st.totalBytes ? (st.totalBytes / (1024 * 1024)).toFixed(1) : ""
    const speedMb = (st.speedBps || 0) >= 1024 * 1024
      ? `${((st.speedBps || 0) / (1024 * 1024)).toFixed(1)} MB/s`
      : (st.speedBps || 0) > 0
        ? `${Math.round((st.speedBps || 0) / 1024)} KB/s`
        : ""
    const parts = [`${Math.round(pct)}%`, totMb ? `${dlMb}/${totMb} MB` : `${dlMb} MB`]
    if (speedMb) parts.push(speedMb)
    if (typeof st.etaSeconds === "number" && st.etaSeconds > 0 && st.etaSeconds < 3600) {
      parts.push(`~${st.etaSeconds}s`)
    }
    return parts.join(" · ")
  }

  const handleDownloadAndInstall = async () => {
    if (!updateInfo) return
    setInstallingUpdate(true)
    setDownloadPercent(0)
    setDownloadProgress(isId ? "Menyiapkan unduhan cepat..." : "Preparing fast download...")
    try {
      if (typeof api.startUpdateDownload === "function" && typeof api.getUpdateDownloadStatus === "function") {
        const startRes = await api.startUpdateDownload(updateInfo.downloadUrl, updateInfo.version)
        if (!startRes || startRes.success === false) {
          throw new Error(startRes?.error || (isId ? "Gagal memulai unduhan pembaruan" : "Failed to start update download"))
        }
        let st = startRes
        while (
          updateMountedRef.current &&
          st.state &&
          !["done", "error", "cancelled", "idle"].includes(st.state)
        ) {
          if (typeof st.percent === "number") setDownloadPercent(st.percent)
          setDownloadProgress(formatUpdateProgressLabel(st))
          await new Promise((resolve) => setTimeout(resolve, 400))
          if (!updateMountedRef.current) return
          st = await api.getUpdateDownloadStatus()
        }
        if (!updateMountedRef.current) return
        if (st.state === "done") {
          setDownloadPercent(100)
          notify(
            st.message || (isId ? "Installer pembaruan berhasil diluncurkan!" : "Update installer launched!"),
            "success"
          )
        } else if (st.state === "cancelled") {
          notify(isId ? "Unduhan pembaruan dibatalkan." : "Update download cancelled.", "neutral")
        } else {
          notify(st.error || (isId ? "Gagal mengunduh pembaruan" : "Failed to download update"), "danger")
        }
      } else if (typeof api.downloadAndInstallUpdate === "function") {
        const res = await api.downloadAndInstallUpdate(updateInfo.downloadUrl)
        if (res.success) {
          notify(
            res.message || (isId ? "Installer pembaruan berhasil diluncurkan!" : "Update installer launched!"),
            "success"
          )
        } else {
          notify(res.error || (isId ? "Gagal mengunduh pembaruan" : "Failed to download update"), "danger")
        }
      } else {
        const targetUrl = updateInfo.downloadUrl || updateInfo.htmlUrl || `https://github.com/${activeRepoSlug}/releases/latest`
        await api.openExternalBrowser(targetUrl)
        notify(isId ? "Membuka link unduhan di peramban web..." : "Opening download link in browser...", "info")
      }
    } catch (err) {
      notify(errorText(err), "danger")
    } finally {
      if (updateMountedRef.current) {
        setInstallingUpdate(false)
        setDownloadProgress("")
        setDownloadPercent(null)
      }
    }
  }

  const handleCancelUpdateDownload = async () => {
    if (typeof api.cancelUpdateDownload === "function") {
      try {
        await api.cancelUpdateDownload()
      } catch (_) {}
    }
  }

  const handleZipUpdate = async () => {
    setZipUpdateState("busy")
    try {
      const res = await api.installUpdateFromZip()
      if (res.cancelled) {
        notify(t("zip_update_cancelled"), "neutral")
        setZipUpdateState("idle")
        return
      }
      if (res.success) {
        setZipUpdateState("done")
        notify(t("zip_update_success"), "success")
      } else {
        setZipUpdateState("idle")
        notify(res.error || t("zip_update_failed"), "danger")
      }
    } catch (err) {
      setZipUpdateState("idle")
      notify(errorText(err), "danger")
    }
  }

  const handleCopyLog = async () => {
    setCopyLogBusy(true)
    try {
      const res = await api.copyLogToClipboard()
      if (res.success) {
        notify(t("copy_log_success"), "success")
      } else {
        notify(t("copy_log_failed"), "danger")
      }
    } catch (err) {
      notify(errorText(err), "danger")
    } finally {
      setCopyLogBusy(false)
    }
  }

  const handleSaveLog = async () => {
    setSaveLogBusy(true)
    try {
      const res = await api.saveLogToFile()
      if (res.cancelled) {
        notify(t("save_log_cancelled"), "neutral")
      } else if (res.success && res.path) {
        notify(`${t("save_log_success")}${res.path}`, "success")
      } else {
        notify(res.error || t("save_log_cancelled"), "danger")
      }
    } catch (err) {
      notify(errorText(err), "danger")
    } finally {
      setSaveLogBusy(false)
    }
  }

  const handleRunBackup = async () => {
    setBackupState("busy")
    try {
      const res = await api.executeBackupDialog()
      if (res && res.cancelled) {
        setBackupState("idle")
        return
      }
      if (res && res.success) {
        setBackupState("done")
        notify(
          `${t("backup_saved_toast", "Backup saved")} · ${res.file || "MyServer_Backup.zip"}`,
          "success",
        )
        window.setTimeout(() => setBackupState("idle"), 2500)
      } else {
        setBackupState("idle")
        notify(res?.error || t("backup_failed_toast", "Failed to create backup archive."), "danger")
      }
    } catch (err) {
      setBackupState("idle")
      notify(errorText(err, settings?.language), "danger")
    }
  }

  const handleConfirmRestore = async () => {
    setRestoreConfirmOpen(false)
    setRestoreState("busy")
    try {
      const res = await api.executeRestoreDialog("", true)
      if (res && res.cancelled) {
        setRestoreState("idle")
        return
      }
      if (res && res.success) {
        setRestoreState("done")
        notify(
          t("restore_done_toast", "Configuration restored. The application will restart."),
          "success",
        )
      } else {
        setRestoreState("idle")
        notify(res?.error || t("restore_failed_toast", "Failed to restore backup archive."), "danger")
      }
    } catch (err) {
      setRestoreState("idle")
      notify(errorText(err, settings?.language), "danger")
    }
  }

  useEffect(() => {
    if (!restoreConfirmOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setRestoreConfirmOpen(false)
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [restoreConfirmOpen])

  const handleCleanCache = async () => {
    setCacheBusy(true)
    try {
      if (typeof api.cleanBrowserCache === "function") {
        await api.cleanBrowserCache()
      } else {
        await api.clearCache()
      }
      notify(t("clean_cache_success"), "success")
    } catch (err) {
      notify(errorText(err), "danger")
    } finally {
      setCacheBusy(false)
    }
  }

  const handleChangeLogFolder = async () => {
    setChangeLogBusy(true)
    try {
      const res = await api.chooseLogFolder()
      if (res.cancelled) {
        // user cancelled
      } else if (res.success && res.logDirectory) {
        setLogDirInfo({
          logDirectory: res.logDirectory,
          defaultDirectory: res.defaultDirectory || logDirInfo.defaultDirectory,
          isCustom: !!res.isCustom,
        })
        notify(`${t("change_log_folder_success")}${res.logDirectory}`, "success")
      } else if (res.error) {
        notify(res.error, "danger")
      }
    } catch (err) {
      notify(errorText(err), "danger")
    } finally {
      setChangeLogBusy(false)
    }
  }

  const handleResetLogFolder = async () => {
    setChangeLogBusy(true)
    try {
      const res = await api.resetLogDirectory()
      if (res.success && res.logDirectory) {
        setLogDirInfo({
          logDirectory: res.logDirectory,
          defaultDirectory: res.defaultDirectory || res.logDirectory,
          isCustom: false,
        })
        notify(t("reset_log_folder_success"), "success")
      } else if (res.error) {
        notify(res.error, "danger")
      }
    } catch (err) {
      notify(errorText(err), "danger")
    } finally {
      setChangeLogBusy(false)
    }
  }

  const toggleLanguage = () => {
    const nextLang = settings?.language === "id" ? "en" : "id"
    void setSetting("language", nextLang).then(() => {
      notify(
        nextLang === "id"
          ? "Bahasa diubah ke Bahasa Indonesia"
          : "Language changed to English",
        "success",
      )
    })
  }

  const isDpapiActive = details?.dpapiActive ?? settings.dpapiActive ?? true

  return (
    <>
      <ViewBody className="space-y-3 pb-6">
        {/* ========================================================= */}
        {/* HERO HEADER: Official App Icon + Version Details (Poin 6) */}
        {/* ========================================================= */}
        <Card className="flex flex-col items-center justify-center p-4 text-center">
          <div className="relative mb-2.5">
            <img
              src="/favicon.png"
              alt="MyServer"
              className="size-16 rounded-2xl shadow-control transition-transform duration-300 hover:scale-105 select-none"
            />
            <span
              className="absolute -bottom-1 -right-1 flex size-5 items-center justify-center rounded-full border-2 border-surface bg-brand text-brand-ink shadow-xs"
              title="Official Companion"
            >
              <Check className="size-3" strokeWidth={3} />
            </span>
          </div>

          <div className="flex flex-col items-center">
            <h2 className="text-base font-bold tracking-tight text-ink">
              MyServer Desktop
            </h2>
            <div className="mt-0.5 flex items-center gap-1.5 text-caption font-semibold">
              <span className="text-ink">
                v<Mono>{activeVersion}</Mono>
              </span>
              <span className={cx(
                "rounded-full px-2 py-0.5 text-micro font-bold",
                useBetaUpdates ? "bg-warning-soft text-warning-ink" : "bg-info-soft text-info-ink",
              )}>
                {activeChannel}
              </span>
            </div>
            <p className="mt-0.5 text-micro text-ink-subtle">
              {activeChannel} Channel · Windows x64 Architecture
            </p>
          </div>

          {/* Unified Software Update Section (Single Auto-Check Toggle + Unified Check/Download Flow) */}
          {updateInfo && !updateInfo.upToDate ? (
            <div
              data-testid="unified-update-available"
              className="mt-3 w-full rounded-tile border border-brand/30 bg-brand/5 p-3 text-left"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="flex flex-col min-w-0">
                  <div className="flex items-center gap-1.5">
                    <Sparkles className="size-4 text-brand shrink-0" />
                    <span className="text-micro font-bold text-ink truncate">
                      {isId ? `Pembaruan Tersedia: v${updateInfo.version}` : `Update Available: v${updateInfo.version}`}
                    </span>
                    <span className="rounded-full bg-brand/15 px-1.5 py-0.5 text-[9px] font-bold text-brand shrink-0">
                      {isId ? "Baru" : "New"}
                    </span>
                  </div>
                  <p className="mt-1 text-nano text-ink-subtle">
                    {isId
                      ? `Versi saat ini v${activeVersion} dapat diperbarui ke v${updateInfo.version}.`
                      : `Current version v${activeVersion} can be updated to v${updateInfo.version}.`}
                  </p>
                </div>
              </div>

              <div className="mt-2.5 flex flex-col gap-1.5 w-full">
                <Button
                  size="sm"
                  variant="primary"
                  icon={Download}
                  block
                  state={installingUpdate ? "busy" : "idle"}
                  busyLabel={downloadProgress || (isId ? "Mengunduh..." : "Downloading...")}
                  onClick={handleDownloadAndInstall}
                  className="h-8 rounded-control text-micro font-semibold shadow-xs justify-center"
                >
                  {isId ? `Unduh & Pasang v${updateInfo.version}` : `Download & Install v${updateInfo.version}`}
                </Button>
                {installingUpdate && (
                  <div className="flex flex-col gap-1 rounded-control border border-line bg-surface-sunken px-2.5 py-2">
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-muted">
                      <div
                        className="h-full rounded-full bg-brand transition-[width] duration-200"
                        style={{ width: `${Math.min(100, Math.max(4, downloadPercent ?? 8))}%` }}
                      />
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-nano text-ink-subtle">
                        {downloadProgress || (isId ? "Menghubungkan..." : "Connecting...")}
                      </span>
                      {typeof api.cancelUpdateDownload === "function" && (
                        <button
                          type="button"
                          onClick={handleCancelUpdateDownload}
                          className="shrink-0 text-nano font-semibold text-danger hover:underline cursor-pointer"
                        >
                          {isId ? "Batal" : "Cancel"}
                        </button>
                      )}
                    </div>
                  </div>
                )}
                <div className="grid grid-cols-2 gap-1.5">
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={RefreshCw}
                    block
                    state={checkingUpdate ? "busy" : "idle"}
                    busyLabel={t("checking_update")}
                    onClick={handleCheckUpdate}
                    className="h-7 rounded-control text-nano font-medium justify-center"
                  >
                    {isId ? "Periksa Ulang" : "Re-check"}
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={ExternalLink}
                    block
                    onClick={() => {
                      const targetUrl = updateInfo.htmlUrl || updateInfo.downloadUrl || `https://github.com/${activeRepoSlug}/releases/latest`
                      api.openExternalBrowser(targetUrl)
                    }}
                    className="h-7 rounded-control text-nano font-medium text-ink-subtle hover:text-ink justify-center"
                  >
                    {isId ? "Buka Link" : "Open Link"}
                  </Button>
                </div>
                <Button
                  size="sm"
                  variant="soft"
                  icon={Archive}
                  block
                  state={zipUpdateState}
                  busyLabel={t("installing_zip")}
                  onClick={handleZipUpdate}
                  className="h-7 rounded-control text-nano font-medium justify-center"
                >
                  {t("install_zip")}
                </Button>
              </div>
            </div>
          ) : (
            <div className="mt-3 flex flex-col gap-2 w-full">
              <Button
                size="sm"
                variant="secondary"
                icon={RefreshCw}
                block
                state={checkingUpdate ? "busy" : "idle"}
                busyLabel={t("checking_update")}
                onClick={handleCheckUpdate}
              >
                {t("check_update")}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                icon={Archive}
                block
                state={zipUpdateState}
                busyLabel={t("installing_zip")}
                onClick={handleZipUpdate}
              >
                {t("install_zip")}
              </Button>
            </div>
          )}

          {/* Single Unified Auto-Check Update Row */}
          <div className="mt-2.5 flex w-full items-center justify-between gap-2 rounded-control border border-line bg-surface-sunken px-3 py-2 text-left">
            <div className="flex min-w-0 items-center gap-2">
              <RefreshCw className="size-3.5 shrink-0 text-brand" aria-hidden="true" />
              <div className="min-w-0 flex flex-col">
                <span className="truncate text-micro font-semibold text-ink">
                  {t("auto_check_update_label", "Check for Updates Automatically")}
                </span>
                <span className="truncate text-nano text-ink-subtle">
                  {t((settings?.autoCheckUpdate ?? true) ? "auto_check_update_on" : "auto_check_update_off")}
                </span>
              </div>
            </div>
            <Toggle
              label={t("auto_check_update_label", "Check for Updates Automatically")}
              checked={settings?.autoCheckUpdate ?? true}
              onChange={(nextVal) => {
                void setSetting("autoCheckUpdate", nextVal).then(() => {
                  notify(
                    nextVal
                      ? (isId ? "Pemeriksaan pembaruan otomatis diaktifkan" : "Automatic update check enabled")
                      : (isId ? "Pemeriksaan pembaruan otomatis dinonaktifkan" : "Automatic update check disabled"),
                    "neutral",
                  )
                })
              }}
            />
          </div>

          {/* Beta Update Channel Toggle Row */}
          <div className="mt-1.5 flex w-full items-center justify-between gap-2 rounded-control border border-line bg-surface-sunken px-3 py-2 text-left">
            <label htmlFor={betaUpdatesId} className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
              <Download className="size-3.5 shrink-0 text-ink-subtle" aria-hidden="true" />
              <div className="min-w-0 flex flex-col">
                <span className="flex items-center gap-1.5 text-micro font-semibold text-ink">
                  <span className="truncate">{t("beta_updates_label", "Receive beta updates")}</span>
                  {useBetaUpdates && (
                    <span className="shrink-0 rounded-control bg-warning-soft px-1.5 py-0.5 text-nano font-semibold text-warning-ink">
                      {t("channel_beta", "Beta")}
                    </span>
                  )}
                </span>
                <span className="truncate text-nano text-ink-subtle">
                  {useBetaUpdates
                    ? t("beta_updates_on", "Subscribed to pre-release builds from the Beta channel.")
                    : t("beta_updates_off", "Using verified releases from the Stable channel.")}
                </span>
              </div>
            </label>
            <Toggle
              id={betaUpdatesId}
              data-testid="toggle-beta-updates"
              label={t("beta_updates_label", "Receive beta updates")}
              checked={useBetaUpdates}
              onChange={(nextVal) => {
                setUpdateInfo(null)
                void setSetting("useBetaUpdates", nextVal).then(() => {
                  notify(
                    nextVal
                      ? t("beta_updates_enabled_toast", "Switched to the Beta update channel.")
                      : t("beta_updates_disabled_toast", "Switched to the Stable update channel."),
                    nextVal ? "warning" : "success",
                  )
                }).catch((e) => notify(errorText(e, settings?.language), "danger"))
              }}
            />
          </div>
        </Card>

        {/* ========================================================= */}
        {/* ACCORDION 1: Sistem & Startup                             */}
        {/* ========================================================= */}
        <AccordionSection
          title={t("sec_system_title")}
          subtitle={t("sec_system_desc")}
          icon={Rocket}
          defaultOpen={true}
        >
          <div className="flex flex-col gap-2.5">
            <div className="divide-y divide-line overflow-hidden rounded-tile border border-line bg-surface">
              <SettingToggleRow
                icon={Rocket}
                label={t("autostart_label")}
                caption={t(settings.autostart ? "autostart_on" : "autostart_off")}
                settingKey="autostart"
              />
              <SettingToggleRow
                icon={ShieldCheck}
                label={t("always_admin_label", isId ? "Selalu jalankan sebagai Administrator" : "Always run as Administrator")}
                caption={t(
                  "always_admin_desc",
                  isId
                    ? "Diperlukan agar Mode PC Gaming dapat mengontrol game berhak Administrator (seperti Genshin Impact). Meminta izin UAC Windows saat dibuka."
                    : "Required for PC Gaming Mode to control elevated games (such as Genshin Impact). Prompts Windows UAC on launch."
                )}
                settingKey="alwaysRunAsAdmin"
              />
              {(Boolean(settings.isRunningAsAdmin) || Boolean(settings.alwaysRunAsAdmin)) && (
                <div className="flex flex-wrap items-center justify-between gap-2 bg-surface-sunken px-3 py-2 text-micro">
                  {Boolean(settings.isRunningAsAdmin) ? (
                    <Chip tone="success" size="sm">
                      <ShieldCheck className="size-3" />
                      {isId ? "Berjalan sebagai Administrator" : "Running as Administrator"}
                    </Chip>
                  ) : (
                    <>
                      <span className="text-ink-subtle">
                        {isId
                          ? "Sesi saat ini berjalan normal. Mulai ulang agar hak Administrator langsung aktif."
                          : "Current session is standard. Restart elevated to apply immediately."}
                      </span>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={async () => {
                          const res = await api.restartAsAdmin?.()
                          if (res?.success) {
                            notify(
                              isId ? "Membuka ulang dengan hak Administrator..." : "Restarting as Administrator...",
                              "success"
                            )
                            await api.quit_app?.()
                          } else {
                            notify(
                              res?.error || (isId ? "Permintaan Administrator dibatalkan." : "Administrator prompt cancelled."),
                              "danger"
                            )
                          }
                        }}
                      >
                        <RefreshCw className="size-3" />
                        {isId ? "Mulai Ulang sebagai Admin" : "Restart as Admin"}
                      </Button>
                    </>
                  )}
                </div>
              )}
              <SettingToggleRow
                icon={AppWindow}
                label={t("openDashboard_label")}
                caption={t(settings.openDashboard ? "openDashboard_on" : "openDashboard_off")}
                settingKey="openDashboard"
              />
              <SettingToggleRow
                icon={PanelTopOpen}
                label={t("autoOpenMiniTray_label")}
                caption={t(settings.autoOpenMiniTray ? "autoOpenMiniTray_on" : "autoOpenMiniTray_off")}
                settingKey="autoOpenMiniTray"
              />
            </div>

            {/* Top-Left Home Dashboard Button Target */}
            <div className="flex flex-col gap-1.5 rounded-tile border border-line bg-surface p-2.5">
              <span className="text-micro font-semibold text-ink">
                {t("dashboard_click_title", "Top-Left Dashboard Shortcut on Home")}
              </span>
              <span className="text-nano text-ink-subtle">
                {t("dashboard_click_subtitle", "Choose which web dashboard opens from the home shortcut icon")}
              </span>
              <div className="grid grid-cols-2 gap-1.5 pt-1">
                <button
                  type="button"
                  data-testid="dashboard-target-zimaos"
                  onClick={() => {
                    void setSetting("dashboardClickTarget", "zimaos")
                    notify(t("dashboard_target_set_zimaos", "Dashboard shortcut set to ZimaOS Dashboard"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1.5 rounded-control px-2 py-1.5 text-nano font-medium transition cursor-pointer border min-w-0",
                    (settings.dashboardClickTarget || "backend") === "zimaos"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <ExternalLink className="size-3 shrink-0" />
                  <span className="truncate">{t("dashboard_target_zimaos", "ZimaOS Dashboard")}</span>
                </button>
                <button
                  type="button"
                  data-testid="dashboard-target-backend"
                  onClick={() => {
                    void setSetting("dashboardClickTarget", "backend")
                    notify(t("dashboard_target_set_backend", "Dashboard shortcut set to Backend Dashboard"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1.5 rounded-control px-2 py-1.5 text-nano font-medium transition cursor-pointer border min-w-0",
                    (settings.dashboardClickTarget || "backend") === "backend"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <AppWindow className="size-3 shrink-0" />
                  <span className="truncate">{t("dashboard_target_backend", "Backend Dashboard")}</span>
                </button>
              </div>
            </div>

            {/* Native Backend Login Mode & Startup Pre-load */}
            <div className="flex flex-col gap-1.5 rounded-tile border border-line bg-surface p-2.5">
              <span className="text-micro font-semibold text-ink">
                {t("backend_login_mode_title", "Backend Native Login Mode")}
              </span>
              <span className="text-nano text-ink-subtle">
                {t("backend_login_mode_sub", "Follow the File Manager Backend session or use independent multi-account login")}
              </span>
              <div className="grid grid-cols-2 gap-1.5 pt-1">
                <button
                  type="button"
                  data-testid="backend-login-follow-fm"
                  onClick={async () => {
                    await setSetting("backendLoginMode", "follow_file_manager")
                    void api.getBackendProfiles?.()
                    notify(t("backend_login_mode_fm_notice", "Backend window follows File Manager login"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1 rounded-control px-2 py-1.5 text-nano font-medium transition cursor-pointer border min-w-0",
                    (settings.backendLoginMode || "follow_file_manager") === "follow_file_manager"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <Lock className="size-3 shrink-0" />
                  <span className="truncate">{t("backend_login_mode_fm", "Follow File Manager")}</span>
                </button>
                <button
                  type="button"
                  data-testid="backend-login-independent"
                  onClick={async () => {
                    await setSetting("backendLoginMode", "independent")
                    void api.getBackendProfiles?.()
                    notify(t("backend_login_mode_indep_notice", "Backend window uses independent login"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1 rounded-control px-2 py-1.5 text-nano font-medium transition cursor-pointer border min-w-0",
                    settings.backendLoginMode === "independent"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <ShieldCheck className="size-3 shrink-0" />
                  <span className="truncate">{t("backend_login_mode_indep", "Independent Login")}</span>
                </button>
              </div>
            </div>

            <div className="overflow-hidden rounded-tile border border-line bg-surface">
              <SettingToggleRow
                icon={AppWindow}
                label={t("backend_preload_label", "Pre-load Backend at Startup")}
                caption={t(
                  settings.backendPreloadOnStartup
                    ? "backend_preload_on"
                    : "backend_preload_off",
                  settings.backendPreloadOnStartup
                    ? "Keep Listen Together ready in background (uses extra RAM)"
                    : "Open Backend window lazily when requested (saves RAM)",
                )}
                settingKey="backendPreloadOnStartup"
              />
            </div>

            {/* Setup Wizard re-entry */}
            <div className="flex items-center justify-between gap-2 rounded-tile border border-line bg-surface p-2.5">
              <div className="flex min-w-0 flex-col">
                <span className="text-micro font-semibold text-ink">
                  {t("wiz_settings_launch_title", "Setup Wizard")}
                </span>
                <span className="text-nano text-ink-subtle">
                  {t("wiz_settings_launch_desc", "Re-run guided connection, login, backend, Syncthing, and VM setup")}
                </span>
              </div>
              <button
                type="button"
                data-testid="settings-open-wizard"
                onClick={() => void openWizard()}
                className="shrink-0 cursor-pointer rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro font-semibold text-ink transition hover:text-brand"
              >
                {t("wiz_settings_launch_btn", "Setup Wizard")}
              </button>
            </div>
          </div>
        </AccordionSection>

        {/* ========================================================= */}
        {/* ACCORDION 1.5: Universal Clipboard & Screenshot Sync      */}
        {/* ========================================================= */}
        <AccordionSection
          title={t("sec_clipboard_title", "Clipboard Sync")}
          subtitle={t("sec_clipboard_desc", "Sync copied text and screenshots with Android")}
          icon={ClipboardCopy}
        >
          <div className="divide-y divide-line overflow-hidden rounded-tile border border-line bg-surface">
            <SettingToggleRow
              icon={ClipboardCopy}
              label={t("clip_send_text_label", "Send copied text")}
              caption={t("clip_send_text_desc", "Send text copied on Windows to Android")}
              settingKey="clipboardSendText"
            />
            <SettingToggleRow
              icon={ClipboardCopy}
              label={t("clip_receive_text_label", "Receive copied text")}
              caption={t("clip_receive_text_desc", "Copy incoming text from Android to Windows")}
              settingKey="clipboardReceiveText"
            />
            <SettingToggleRow
              icon={FileText}
              label={t("clip_send_image_label", "Send screenshots")}
              caption={t("clip_send_image_desc", "Send Windows screenshots to Android")}
              settingKey="clipboardSendImage"
            />
            <SettingToggleRow
              icon={FileText}
              label={t("clip_receive_image_label", "Receive screenshots")}
              caption={t("clip_receive_image_desc", "Copy incoming Android screenshots to Windows")}
              settingKey="clipboardReceiveImage"
            />
            <SettingToggleRow
              icon={ClipboardCopy}
              label={t("remote_input_label", isId ? "Izinkan Remote Control" : "Allow Remote Control")}
              caption={t(
                "remote_input_desc",
                isId
                  ? "Mati secara default. Izinkan ponsel dengan akun yang sama mengontrol mouse, keyboard, media, dan gamepad Xbox di PC ini."
                  : "Off by default. Allow your phone on the same account to control mouse, keyboard, media, and Xbox gamepad on this PC."
              )}
              settingKey="remoteInputEnabled"
            />
            {Boolean(settings.remoteInputEnabled) && (
              <div className="flex flex-wrap items-center justify-between gap-2 bg-surface-sunken px-3 py-2 text-micro text-ink-subtle">
                <span>
                  {isId
                    ? "Mode gamepad Xbox XInput penuh membutuhkan driver ViGEmBus di Windows."
                    : "Full Xbox 360 XInput controller emulation requires the ViGEmBus driver on Windows."}
                </span>
                <a
                  href="https://github.com/nefarius/ViGEmBus/releases/latest"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-semibold text-accent-ink hover:underline"
                >
                  ViGEmBus Driver
                  <ExternalLink className="size-3" />
                </a>
              </div>
            )}
            <SettingToggleRow
              icon={Share2}
              label={t(
                "cross_open_label",
                isId ? "Terima berkas dari akun lain" : "Accept files from other accounts"
              )}
              caption={t(
                "cross_open_desc",
                isId
                  ? "Mati secara default. Izinkan pengguna lain di server ini mengirim berkas ke PC ini setelah Anda menyetujuinya."
                  : "Off by default. Lets other users on this server send a file to open or save on this PC after you approve it."
              )}
              settingKey="allowCrossAccountOpen"
            />
            <div className="flex flex-col gap-2 rounded-tile border border-line bg-surface p-2.5">
              <div className="flex items-start gap-2">
                <FolderOpen className="size-4 text-brand shrink-0 mt-0.5" />
                <div className="min-w-0 flex-1">
                  <div className="text-micro font-semibold text-ink">
                    {isId ? "Folder terima kiriman (MyServer Share)" : "Incoming files folder (MyServer Share)"}
                  </div>
                  <div className="text-nano text-ink-subtle mt-0.5 break-all font-mono">
                    {settings.shareReceiveDir || settings.shareReceiveDefaultDir || "Downloads\\MyServer Share"}
                  </div>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={async () => {
                    const pickerTitle = isId
                      ? "Pilih Drive atau Folder Induk (Otomatis Buat MyServer Share)"
                      : "Choose Drive or Parent Folder (Auto-Creates MyServer Share)"
                    const res = api.browseShareReceiveFolder
                      ? await api.browseShareReceiveFolder(pickerTitle)
                      : await api.chooseFolder(pickerTitle)
                    if (res?.success && res.path) {
                      await setSetting("shareReceiveDir", res.path)
                      notify(
                        isId ? `Folder MyServer Share disiapkan: ${res.path}` : `MyServer Share folder ready: ${res.path}`,
                        "success"
                      )
                    } else if (res?.error) {
                      notify(res.error, "danger")
                    }
                  }}
                >
                  {isId ? "Pilih Folder" : "Browse Folder"}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={async () => {
                    const res = await api.openShareReceiveFolder?.()
                    if (res && !res.success) {
                      notify(res.error || (isId ? "Gagal membuka folder." : "Failed to open folder."), "danger")
                    }
                  }}
                >
                  {isId ? "Buka Folder" : "Open Folder"}
                </Button>
                {Boolean(
                  settings.shareReceiveDir &&
                  settings.shareReceiveDefaultDir &&
                  settings.shareReceiveDir !== settings.shareReceiveDefaultDir
                ) && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={async () => {
                      await setSetting("shareReceiveDir", settings.shareReceiveDefaultDir || "")
                      notify(isId ? "Dikembalikan ke folder default." : "Restored default folder.", "neutral")
                    }}
                  >
                    {isId ? "Default" : "Reset"}
                  </Button>
                )}
              </div>
              <div className="border-t border-line pt-2 mt-0.5 flex flex-col gap-2">
                <label className="flex items-start gap-2 rounded-control border border-line bg-surface-sunken px-2.5 py-2 cursor-pointer text-micro text-ink">
                  <input
                    type="checkbox"
                    checked={Boolean(settings.autoAcceptCrossAccount)}
                    onChange={async (e) => {
                      const nextVal = Boolean(e.target.checked)
                      await setSetting("autoAcceptCrossAccount", nextVal)
                      notify(
                        nextVal
                          ? (isId ? "Selalu terima otomatis untuk semua akun aktif." : "Auto-accept enabled for all incoming transfers.")
                          : (isId ? "Konfirmasi masuk diaktifkan kembali." : "Incoming transfer confirmation restored."),
                        "neutral"
                      )
                    }}
                    className="size-4 mt-0.5 accent-brand shrink-0 cursor-pointer"
                  />
                  <span className="flex flex-col">
                    <span className="font-semibold">
                      {isId ? "Selalu terima kiriman otomatis" : "Always accept incoming files automatically"}
                    </span>
                    <span className="text-nano text-ink-subtle">
                      {isId
                        ? "Langsung simpan atau buka kiriman masuk tanpa dialog konfirmasi."
                        : "Save or open incoming transfers right away without the 60s confirmation dialog."}
                    </span>
                  </span>
                </label>

                <div className="text-micro font-semibold text-ink">
                  {isId ? "Akun tepercaya (selalu terima)" : "Trusted accounts (always accept)"}
                </div>
                <div className="flex items-center gap-1.5">
                  <input
                    type="text"
                    value={trustedSenderDraft}
                    onChange={(e) => setTrustedSenderDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") void addTrustedSenderDraft()
                    }}
                    placeholder={isId ? "Tambah @username..." : "Add @username..."}
                    className="flex-1 min-w-0 h-9 rounded-control border border-line bg-surface-sunken px-2.5 text-micro text-ink outline-none focus:border-brand"
                  />
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => void addTrustedSenderDraft()}
                  >
                    {isId ? "Tambah" : "Add"}
                  </Button>
                </div>
                {Array.isArray(settings.trustedShareSenders) && settings.trustedShareSenders.length > 0 ? (
                  <div className="flex flex-col gap-1">
                    {settings.trustedShareSenders.map((uname) => (
                      <label
                        key={uname}
                        className="flex items-center justify-between gap-2 rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 text-micro text-ink cursor-pointer"
                      >
                        <span className="inline-flex items-center gap-2 min-w-0">
                          <input
                            type="checkbox"
                            checked
                            onChange={async () => {
                              const nextList = (settings.trustedShareSenders || []).filter((x) => x !== uname)
                              await setSetting("trustedShareSenders", nextList)
                              notify(
                                isId ? `@${uname} dihapus dari daftar selalu terima.` : `Removed @${uname} from always accept.`,
                                "neutral"
                              )
                            }}
                            className="size-4 accent-brand shrink-0 cursor-pointer"
                          />
                          <span className="truncate font-medium">@{uname}</span>
                        </span>
                        <span className="text-nano text-ink-subtle shrink-0">
                          {isId ? "Selalu terima" : "Always accept"}
                        </span>
                      </label>
                    ))}
                  </div>
                ) : (
                  <p className="text-nano text-ink-subtle">
                    {isId
                      ? "Tambahkan @username di atas atau centang 'Selalu terima' saat ada kiriman masuk."
                      : "Add a @username above or check 'Always accept' on an incoming prompt."}
                  </p>
                )}
              </div>
            </div>
          </div>
        </AccordionSection>

        {/* ========================================================= */}
        {/* ACCORDION 2: Tampilan, Bahasa & Keamanan Vault            */}
        {/* ========================================================= */}
        <AccordionSection
          title={t("sec_lang_vault_title")}
          subtitle={t("sec_lang_vault_desc")}
          icon={Languages}
          badge={
            <Chip
              tone={isDpapiActive ? "success" : "warning"}
              size="sm"
              icon={isDpapiActive ? ShieldCheck : Lock}
            >
              {isDpapiActive ? "DPAPI Vault" : "Vault Plain"}
            </Chip>
          }
        >
          <div className="flex flex-col gap-3">

            {/* Language Selector */}
            <div className="flex flex-col gap-1.5 rounded-tile border border-line bg-surface p-2.5">
              <span className="text-micro font-semibold text-ink">
                {t("language_title")}
              </span>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => {
                    void setSetting("language", "en")
                    notify(t("lang_switched_en"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1.5 rounded-control px-2.5 py-1.5 text-micro font-medium transition cursor-pointer border",
                    (settings.language || "en") === "en"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <span>{t("lang_en")}</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    void setSetting("language", "id")
                    notify(t("lang_switched_id"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1.5 rounded-control px-2.5 py-1.5 text-micro font-medium transition cursor-pointer border",
                    settings?.language === "id"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <span>{t("lang_id")}</span>
                </button>
              </div>
            </div>

            {/* Theme Selector (Dark / Light) */}
            <div className="flex items-center justify-between rounded-tile border border-line bg-surface p-2.5">
              <div className="flex items-center gap-2">
                <Sparkles className="size-4 text-brand shrink-0" />
                <div className="flex flex-col">
                  <span className="text-micro font-semibold text-ink">
                    {t("theme_label", "Tema Tampilan")}
                  </span>
                  <span className="text-nano text-ink-subtle">
                    {settings?.theme === "light"
                      ? t("theme_light", "Light (Classic Silver)")
                      : t("theme_dark", "Dark (Obsidian Console)")}
                  </span>
                </div>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => {
                    void setSetting("theme", "dark")
                    notify(isId ? "Tema Gelap diaktifkan" : "Dark theme activated", "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1.5 rounded-control px-2.5 py-1.5 text-micro font-medium transition cursor-pointer border",
                    settings?.theme !== "light"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <span>Dark</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    void setSetting("theme", "light")
                    notify(isId ? "Tema Terang diaktifkan" : "Light theme activated", "success")
                  }}
                  className={cx(
                    "flex items-center justify-center gap-1.5 rounded-control px-2.5 py-1.5 text-micro font-medium transition cursor-pointer border",
                    settings?.theme === "light"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <span>Light</span>
                </button>
              </div>
            </div>

            {/* DPAPI Security Info */}
            <div className="flex items-center justify-between rounded-tile border border-line bg-surface p-2.5 text-micro">
              <div className="flex items-center gap-2">
                <ShieldCheck
                  className={cx(
                    "size-4 shrink-0",
                    isDpapiActive ? "text-success" : "text-warning",
                  )}
                />
                <div className="flex flex-col">
                  <span className="font-semibold text-ink">
                    Windows DPAPI Enkripsi Kredensial
                  </span>
                  <span className="text-ink-subtle">
                    {isDpapiActive
                      ? "Kunci token dan konfigurasi dilindungi Windows DPAPI hardware vault"
                      : "DPAPI fallback mode standar"}
                  </span>
                </div>
              </div>
              <Chip tone={isDpapiActive ? "success" : "neutral"} size="sm">
                {isDpapiActive ? t("dpapi_active") : t("dpapi_inactive")}
              </Chip>
            </div>
          </div>
        </AccordionSection>

        {/* ========================================================= */}
        {/* ACCORDION 3: Integrasi Storage & Jaringan (Poin 5)        */}
        {/* ========================================================= */}
        <AccordionSection
          title={t("sec_storage_net_title")}
          subtitle={t("sec_storage_net_desc")}
          icon={HardDrive}
        >
          <div className="flex flex-col gap-2.5">
            {/* File Manager Target Selection (3 Options: Explorer, ZimaOS, Backend File Manager) */}
            <div className="flex flex-col gap-1.5 rounded-tile border border-line bg-surface p-2.5">
              <span className="text-micro font-semibold text-ink">
                {t("fm_click_title")}
              </span>
              <span className="text-nano text-ink-subtle">
                {t("fm_click_subtitle")}
              </span>
              <div className="flex flex-col gap-1.5 pt-1">
                <button
                  type="button"
                  data-testid="fm-target-explorer"
                  onClick={() => {
                    void setSetting("fileManagerClickTarget", "explorer")
                    notify(t("fm_target_set_explorer"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-between gap-2 rounded-control px-2.5 py-1.5 text-micro font-medium transition cursor-pointer border",
                    (settings.fileManagerClickTarget || "explorer") === "explorer"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <HardDrive className="size-3.5 shrink-0" />
                    <span className="truncate">{t("fm_target_explorer")}</span>
                  </span>
                  {(settings.fileManagerClickTarget || "explorer") === "explorer" && (
                    <Check className="size-3.5 shrink-0" strokeWidth={2.5} />
                  )}
                </button>
                <button
                  type="button"
                  data-testid="fm-target-zimaos"
                  onClick={() => {
                    void setSetting("fileManagerClickTarget", "zimaos")
                    notify(t("fm_target_set_zimaos"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-between gap-2 rounded-control px-2.5 py-1.5 text-micro font-medium transition cursor-pointer border",
                    settings.fileManagerClickTarget === "zimaos"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <Folder className="size-3.5 shrink-0" />
                    <span className="truncate">{t("fm_target_zimaos")}</span>
                  </span>
                  {settings.fileManagerClickTarget === "zimaos" && (
                    <Check className="size-3.5 shrink-0" strokeWidth={2.5} />
                  )}
                </button>
                <button
                  type="button"
                  data-testid="fm-target-backend"
                  onClick={() => {
                    void setSetting("fileManagerClickTarget", "backend")
                    notify(t("fm_target_set_backend", "File Manager click action set to Backend File Manager"), "success")
                  }}
                  className={cx(
                    "flex items-center justify-between gap-2 rounded-control px-2.5 py-1.5 text-micro font-medium transition cursor-pointer border",
                    settings.fileManagerClickTarget === "backend"
                      ? "bg-brand text-brand-ink border-transparent font-semibold shadow-xs"
                      : "bg-surface-sunken text-ink-subtle border-line hover:text-ink",
                  )}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <FolderOpen className="size-3.5 shrink-0" />
                    <span className="truncate">{t("fm_target_backend", "Backend File Manager")}</span>
                  </span>
                  {settings.fileManagerClickTarget === "backend" && (
                    <Check className="size-3.5 shrink-0" strokeWidth={2.5} />
                  )}
                </button>
              </div>
            </div>

            {/* Storage & Network Startup Toggles */}
            <div className="divide-y divide-line overflow-hidden rounded-tile border border-line bg-surface">
              <SettingToggleRow
                icon={HardDrive}
                label={t("autoMountSmb_label")}
                caption={t(settings.autoMountSmb ? "autoMountSmb_on" : "autoMountSmb_off")}
                settingKey="autoMountSmb"
              />
              <div className="flex items-center gap-2.5 px-3 py-2 transition-colors duration-150 hover:bg-surface-sunken">
                <Share2
                  className="size-4 shrink-0 text-ink-subtle"
                  strokeWidth={2}
                  aria-hidden
                />
                <label htmlFor={explorerCtxId} className="min-w-0 flex-1 cursor-pointer">
                  <span className="block text-label font-medium text-ink">
                    {t("explorer_ctx_label")}
                  </span>
                  <span className="block text-micro text-ink-subtle">
                    {t(contextMenuChecked ? "explorer_ctx_on" : "explorer_ctx_off")}
                  </span>
                </label>
                <Toggle
                  id={explorerCtxId}
                  label={t("explorer_ctx_label")}
                  checked={contextMenuChecked}
                  disabled={contextMenuBusy}
                  onChange={(next) => void handleToggleExplorerContextMenu(next)}
                />
              </div>
              <div
                data-testid="explorer-ctx-win11-hint"
                className="border-t border-line/60 bg-surface-sunken px-4 py-2 flex items-start gap-2"
              >
                <Info className="size-4 shrink-0 text-info-ink" aria-hidden />
                <p className="text-caption font-normal text-ink-subtle">
                  {t("explorer_ctx_win11_hint")}
                </p>
              </div>
              <div className="flex items-center gap-2.5 px-3 py-2 transition-colors duration-150 hover:bg-surface-sunken">
                <ClipboardCopy
                  className="size-4 shrink-0 text-ink-subtle"
                  strokeWidth={2}
                  aria-hidden
                />
                <label htmlFor={explorerHotkeyId} className="min-w-0 flex-1 cursor-pointer">
                  <span className="block text-label font-medium text-ink">
                    {t("xfer_hotkey_label")}
                  </span>
                  <span className="block text-micro text-ink-subtle">
                    {t(explorerHotkeyChecked ? "xfer_hotkey_on" : "xfer_hotkey_off")}
                  </span>
                </label>
                <Toggle
                  id={explorerHotkeyId}
                  label={t("xfer_hotkey_label")}
                  checked={explorerHotkeyChecked}
                  disabled={explorerHotkeyBusy}
                  onChange={(next) => void handleToggleExplorerHotkey(next)}
                />
              </div>
              <div className="border-t border-line/60 bg-surface-sunken px-4 py-2 flex items-start gap-2">
                <Info className="size-4 shrink-0 text-info-ink" aria-hidden />
                <p className="text-caption font-normal text-ink-subtle">
                  {t("xfer_hotkey_hint")}
                </p>
              </div>
            </div>
          </div>
        </AccordionSection>

        {/* ========================================================= */}
        {/* ACCORDION 4: Data & Maintenance                           */}
        {/* ========================================================= */}
        <AccordionSection
          title={t("sec_data_maint_title", "Data & Maintenance")}
          subtitle={t("sec_data_maint_desc", "Configuration backup (.zip) and WebView2 cache")}
          icon={Archive}
        >
          <div className="flex flex-col gap-2.5">
            <div className="overflow-hidden rounded-tile border border-line bg-surface p-1">
              <ActionRow
                icon={FileArchive}
                tone="success"
                title={t("backup_config_title", "Backup configuration")}
                tag=".zip"
                caption={t("backup_config_caption", "Export settings and server profiles without browser cache")}
                busyCaption={t("backup_config_busy", "Creating .zip archive...")}
                doneCaption={t("backup_config_done", "Backup saved (.zip)")}
                state={backupState}
                onClick={() => void handleRunBackup()}
              />
              <div className="mx-2 h-px bg-line" />
              <ActionRow
                icon={ArchiveRestore}
                tone="warning"
                title={t("restore_config_title", "Restore configuration")}
                tag=".zip"
                caption={t("restore_config_caption", "Import a .zip backup with automatic rollback on error")}
                busyCaption={t("restore_config_busy", "Validating archive and restoring...")}
                doneCaption={t("restore_config_done", "Restored · Restarting app")}
                state={restoreState}
                onClick={() => setRestoreConfirmOpen(true)}
              />
            </div>

            <div className="flex items-center justify-between gap-2 rounded-tile border border-line bg-surface p-2.5">
              <div className="flex min-w-0 flex-1 items-center gap-2">
                <Eraser className="size-4 shrink-0 text-ink-subtle" aria-hidden="true" />
                <div className="flex min-w-0 flex-col">
                  <span className="truncate text-micro font-semibold text-ink">
                    {t("clean_cache_btn")}
                  </span>
                  <span className="text-nano text-ink-subtle leading-snug">
                    {t("clean_cache_desc")}
                  </span>
                </div>
              </div>
              <Button
                size="sm"
                variant="soft"
                state={cacheBusy ? "busy" : "idle"}
                busyLabel={isId ? "Membersihkan..." : "Clearing..."}
                onClick={handleCleanCache}
                className="h-7 shrink-0 text-micro px-2.5"
              >
                {t("clean_cache_btn")}
              </Button>
            </div>

            <div className="overflow-hidden rounded-tile border border-line bg-surface">
              <SettingToggleRow
                icon={Eraser}
                label={t("auto_clean_exit_title", "Auto-clean cache on exit")}
                caption={t(
                  settings.autoCleanOnExit ? "auto_clean_exit_on" : "auto_clean_exit_off",
                  settings.autoCleanOnExit
                    ? "Clears temporary WebView2 cache when closing the app"
                    : "Keeps browser cache between sessions",
                )}
                settingKey="autoCleanOnExit"
              />
            </div>
          </div>
        </AccordionSection>

        {/* ========================================================= */}
        {/* ACCORDION 5: Diagnostik & Log                             */}
        {/* ========================================================= */}
        <AccordionSection
          title={t("sec_diag_logs_title")}
          subtitle={t("sec_diag_logs_desc")}
          icon={FileText}
        >
          <div className="flex flex-col gap-2.5">
            {/* Primary Log Action Buttons (Copy & Change Directory) */}
            <div className="grid grid-cols-2 gap-2">
              <Button
                size="sm"
                variant="secondary"
                icon={ClipboardCopy}
                block
                state={copyLogBusy ? "busy" : "idle"}
                busyLabel="Menyalin..."
                onClick={handleCopyLog}
                title={t("copy_log_desc")}
                className="min-w-0 truncate text-[11px] px-2"
              >
                <span className="truncate">{t("copy_log_btn")}</span>
              </Button>
              <Button
                size="sm"
                variant="secondary"
                icon={FolderOpen}
                block
                state={changeLogBusy ? "busy" : "idle"}
                busyLabel="Mengubah..."
                onClick={handleChangeLogFolder}
                title={t("change_log_folder_desc")}
                className="min-w-0 truncate text-[11px] px-2"
              >
                <span className="truncate">{t("change_log_folder_btn")}</span>
              </Button>
            </div>

            {/* Active Log Directory Badge & Reset Option */}
            <div className="flex flex-col gap-1.5 rounded-tile border border-line bg-surface p-2.5 text-micro">
              <div className="flex items-center justify-between">
                <span className="font-medium text-ink-subtle">{t("log_folder_active")}</span>
                <span className={`text-[10px] font-semibold px-1.5 py-0.5 rounded ${logDirInfo.isCustom ? "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300" : "bg-neutral-100 text-neutral-600 dark:bg-neutral-800 dark:text-neutral-400"}`}>
                  {logDirInfo.isCustom ? t("log_folder_custom_badge") : t("log_folder_default_badge")}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-mono text-nano text-ink select-all" title={logDirInfo.logDirectory}>
                  {logDirInfo.logDirectory || "Default App Folder"}
                </span>
                {logDirInfo.isCustom && (
                  <button
                    type="button"
                    onClick={handleResetLogFolder}
                    disabled={changeLogBusy}
                    className="shrink-0 text-nano text-brand hover:underline font-medium"
                    title={t("reset_log_folder_btn")}
                  >
                    {t("reset_log_folder_btn")}
                  </button>
                )}
              </div>
            </div>

            {/* Log Explorer & Notepad Actions (Auto-Layout Contained Grid, Zero Overflow) */}
            <div className="grid grid-cols-2 gap-2">
              <Button
                size="sm"
                variant="secondary"
                icon={FileText}
                block
                onClick={() => {
                  api.openLogFile()
                  notify(t("opening_log_notepad"), "info")
                }}
                title={t("open_log_file_desc")}
                className="min-w-0 truncate text-[11px] px-2"
              >
                <span className="truncate">{t("open_log_file")}</span>
              </Button>
              <Button
                size="sm"
                variant="secondary"
                icon={FolderOpen}
                block
                onClick={() => {
                  api.openLogFolder()
                  notify(t("opening_log_folder"), "info")
                }}
                title={t("open_log_folder_desc")}
                className="min-w-0 truncate text-[11px] px-2"
              >
                <span className="truncate">{t("open_log_folder")}</span>
              </Button>
            </div>
          </div>
        </AccordionSection>
      </ViewBody>

      {restoreConfirmOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="restore-confirm-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={() => setRestoreConfirmOpen(false)}
        >
          <div
            className="w-full max-w-[320px] rounded-card border border-line bg-surface p-4 shadow-panel"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 id="restore-confirm-title" className="text-body font-bold text-ink">
              {t("restore_confirm_title", "Restore configuration from .zip?")}
            </h3>
            <p className="mt-1.5 text-micro leading-relaxed text-ink-subtle">
              {t(
                "restore_confirm_desc",
                "Current server settings and profiles will be replaced. A rollback copy is saved automatically if restore fails.",
              )}
            </p>
            <div className="mt-4 flex justify-end gap-2">
              <Button
                size="sm"
                variant="secondary"
                onClick={() => setRestoreConfirmOpen(false)}
              >
                {t("cancel", "Cancel")}
              </Button>
              <Button
                size="sm"
                variant="primary"
                onClick={() => void handleConfirmRestore()}
              >
                {t("restore_confirm_action", "Select .zip & Restore")}
              </Button>
            </div>
          </div>
        </div>
      )}

      <FooterStatus
        showNoticePill={false}
        title={t("client_status")}
        chips={
          <>
            <TrayChip
              onClick={toggleLanguage}
              title={t("lang_chip")}
            >
              {t("lang_chip")}
            </TrayChip>
            <TrayChip
              tone={isDpapiActive ? "success" : "danger"}
              title={isDpapiActive ? t("dpapi_tooltip_active") : t("dpapi_tooltip_inactive")}
            >
              {isDpapiActive ? t("dpapi_active") : t("dpapi_inactive")}
            </TrayChip>
            <TrayChip
              icon={RotateCcw}
              title={t("reset_default")}
              onClick={() => {
                resetSettings()
                  .then(() =>
                    notify(t("reset_success"), "neutral"),
                  )
                  .catch((e) => notify(errorText(e), "danger"))
              }}
            >
              Reset
            </TrayChip>
          </>
        }
      />
    </>
  )
}
