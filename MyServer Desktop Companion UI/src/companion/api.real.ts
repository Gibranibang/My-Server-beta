import type { BackendRouteConfigPayload, CompanionApi, UpdateInfo } from "./api"
import { APP_VERSION, APP_CHANNEL } from "./version"

import { setServerIp, setServerUrl, setDefaultMac, DEFAULT_SETTINGS } from "./api"

import type {
  Drive,
  Metrics,
  PowerState,
  Settings,
  WebApp,
  SyncthingFullStatus,
  SyncthingFolderTask,
  ServerDetails,
  SyncthingConfigData,
  WizardCommitServerPayload,
  BackendDeploySource,
  VirtualMachine,
  FileManagerSourceStatus,
  FileManagerSourcePayload,
  ExplorerOpenResult,
  ShareTargetInfo,
  ShareResolveResult,
  ShareListResponse,
  ShareCreatePayload,
  ShareCreateResult,
  QuickShareResult,
  ShareSettingsResult,
  ShareRevokeResult,
  ExplorerContextMenuResult,
  InternalShareRole,
  ShareAccountCandidatesResponse,
  AccountShareListResponse,
  AccountShareMutateResult,
  ExplorerClipboardItem,
  ExplorerClipboardState,
  TransferWindowMode,
  TransferConflictAction,
  TransferStatusResponse,
  QuickPickerBrowseResponse,
  TransferPastePayload,
  IncomingCrossOpenRequest,
  ShareDeviceTarget,
} from "./types"



function normalizeExplorerOpenResult(res: any): ExplorerOpenResult {
  if (res && typeof res === "object") {
    const errMsg =
      typeof res.error === "string"
        ? res.error
        : typeof res.message === "string"
          ? res.message
          : undefined
    return {
      success: res.success !== undefined ? Boolean(res.success) : true,
      error: errMsg,
      message: typeof res.message === "string" ? res.message : undefined,
      drive: typeof res.drive === "string" ? res.drive : undefined,
      host: typeof res.host === "string" ? res.host : undefined,
      unc: typeof res.unc === "string" ? res.unc : undefined,
      target: typeof res.target === "string" ? res.target : undefined,
    }
  }
  return { success: true }
}

const round1 = (v: number) => Math.round(v * 10) / 10

function extractErrorMessage(err: unknown, fallback: string): string {
  if (typeof err === "string" && err.trim()) return err.trim()
  if (err instanceof Error && err.message && err.message.trim()) return err.message.trim()
  if (err && typeof err === "object") {
    if ("message" in err && typeof (err as any).message === "string" && (err as any).message.trim()) {
      return (err as any).message.trim()
    }
    if ("error" in err && typeof (err as any).error === "string" && (err as any).error.trim()) {
      return (err as any).error.trim()
    }
  }
  return fallback
}

function assertCoreSuccess(res: any, fallback: string): void {
  if (res && typeof res === "object" && (res.success === false || res.status === "error")) {
    throw new Error(extractErrorMessage(res, fallback))
  }
}

type TauriInvokeFn = (cmd: string, args?: Record<string, unknown>) => Promise<any>

function getTauriInvoke(): TauriInvokeFn | null {
  if (typeof window === "undefined") return null
  const w = window as any
  if (typeof w.__TAURI_INTERNALS__?.invoke === "function") {
    return (cmd: string, args?: Record<string, unknown>) => w.__TAURI_INTERNALS__.invoke(cmd, args)
  }
  if (typeof w.__TAURI__?.core?.invoke === "function") {
    return (cmd: string, args?: Record<string, unknown>) => w.__TAURI__.core.invoke(cmd, args)
  }
  return null
}

async function callCoreApi(endpoint: string, payload: Record<string, unknown> = {}): Promise<any> {
  const invoke = getTauriInvoke()
  if (invoke) {
    return await invoke("call_core_api", { endpoint, payload })
  }
  const pyApi = await getPyApi()
  if (pyApi) {
    const fn = pyApi[endpoint] ?? pyApi[endpoint.replace(/\//g, "_")]
    if (typeof fn === "function") {
      return await fn(payload)
    }
  }
  if (typeof fetch !== "undefined") {
    const res = await fetch(`http://127.0.0.1:48123/api/${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
    return await res.json()
  }
  throw new Error("Core API unavailable")
}

function notifyBackendProxyChanged(resolveRoute = false): void {
  const invoke = getTauriInvoke()
  if (!invoke) return
  invoke("sync_backend_profiles")
    .then(() => {
      if (resolveRoute) {
        return invoke("resolve_active_backend_route", { forceLeaveLan: false })
      }
      return undefined
    })
    .catch(() => {})
}



/** Helper to interact with Python backend safely (supports Tauri Native IPC invoke and pywebview) */

async function getPyApi(): Promise<any> {

  const w = window as any



  // Detect Tauri runtime immediately (Zero latency / Zero pywebview timeout)

  const invoke = getTauriInvoke()

  if (invoke) {



    const tauriProxy: any = new Proxy({}, {

      get(_target, prop: string | symbol) {

        if (typeof prop === "symbol" || prop === "then" || prop === "toJSON" || prop === "constructor") {

          return undefined

        }

        const propStr = String(prop)

        if (propStr === 'minimize') {

          return async () => invoke('minimize_window')

        }

        if (propStr === 'hide_flyout' || prop === 'hide') {

          return async () => invoke('hide_window')

        }

        if (propStr === 'quit_app' || prop === 'exit') {

          return async () => {

            try {

              await invoke('call_core_api', { endpoint: 'quit_app', payload: {} })

            } catch {}

            return invoke('exit_app')

          }

        }



        // Native Tauri Command RPC forwarding directly to Core Service (Zero CORS / Zero Browser Sandbox blocks)

        return async (...args: any[]) => {

          let payload: any = {}

          if (args.length === 1 && typeof args[0] === 'object' && !Array.isArray(args[0])) {

            payload = args[0]

          } else if (args.length > 0) {

            payload = {

              arg: args[0],

              args: args,

              name: args[0],

              url: args.length > 1 ? args[1] : args[0],

              serverId: args[0],

              routeId: args[0],

              profileName: args[0],

            }

          }

          return invoke('call_core_api', {

            endpoint: propStr,

            payload: payload,

          })

        }

      }

    })



    return tauriProxy

  }



  // PyWebView fallback

  if (w.pywebview && w.pywebview.api) {

    return w.pywebview.api

  }



  return null

}



export function createRealApi(): CompanionApi {

  let power: PowerState = "online"

  const powerListeners = new Set<(p: PowerState) => void>()
  const metricsListeners = new Set<(m: Metrics) => void>()

  let currentMetrics: Metrics = {
    cpu: 0,
    ram: 0,
    hdd: 0,
    lanDown: 0,
    lanHistory: Array(12).fill(0),
    syncUp: 0,
    syncDown: 0,
  }

  let currentDrives: Drive[] = []
  let currentSettings: Settings = DEFAULT_SETTINGS
  let syncRequests = 0

  const notifyMetrics = (m: Metrics) => {
    metricsListeners.forEach((fn) => fn(m))
  }

  const setPower = (next: PowerState) => {
    if (power !== next) {
      power = next
      powerListeners.forEach((fn) => fn(next))
    }
  }

  let rebootTimestamp = 0
  let rebootSawOffline = false
  let wakeTimestamp = 0
  let isPollingRunning = false
  let pollTimeoutId: number | undefined
  let isPollInProgress = false
  let pendingImmediatePoll = false
  let hasEmittedInitialOnlineRefresh = false

  const parseStateToMetrics = (state: any): Metrics => {
    if (state.ip) {
      setServerIp(state.ip)
    }
    if (state.server_url) {
      setServerUrl(state.server_url)
    }

    const speedDownKb = Number(state.speed_down || 0)
    const speedUpKb = Number(state.speed_up || 0)
    const lanDownMb = round1(speedDownKb / 1024)
    const syncDownMb = round1(Number(state.sync_down || speedDownKb) / 1024)
    const syncUpMb = round1(Number(state.sync_up || speedUpKb) / 1024)
    const newHistory = [...currentMetrics.lanHistory.slice(1), lanDownMb]

    currentMetrics = {
      cpu: Math.round(Number(state.cpu_percent || 0)),
      ram: Math.round(Number(state.ram_percent || 0)),
      hdd: Math.round(Number(state.disk_percent || 0)),
      lanDown: lanDownMb,
      lanHistory: newHistory,
      syncUp: syncUpMb,
      syncDown: syncDownMb,
      speedDownStr: state.speed_down_str || `${lanDownMb} MB/s`,
      speedUpStr: state.speed_up_str || `${syncUpMb} MB/s`,
      speedDownBps: Number(state.speed_down_bps || 0),
      speedUpBps: Number(state.speed_up_bps || 0),
      isAdmin: Boolean(state.is_admin),
      cpuWattage: state.cpu_wattage !== undefined ? Number(state.cpu_wattage) : undefined,
      cpuTemp: state.cpu_temperature !== undefined && state.cpu_temperature !== null ? Number(state.cpu_temperature) : null,
      ramUsedBytes: state.ram_used_bytes !== undefined ? Number(state.ram_used_bytes) : undefined,
      ramTotalBytes: state.ram_total_bytes !== undefined ? Number(state.ram_total_bytes) : undefined,
      storageUsedBytes: state.storage_used_bytes !== undefined ? Number(state.storage_used_bytes) : undefined,
      storageTotalBytes: state.storage_total_bytes !== undefined ? Number(state.storage_total_bytes) : undefined,
      storagePartitions: Array.isArray(state.storage_partitions) ? state.storage_partitions : undefined,
      smbSource: state.smb_source === "backend" ? "backend" : state.smb_source === "zimaos" ? "zimaos" : undefined,
      smbSyncing: Boolean(state.smb_syncing),
      smbSyncReason: typeof state.smb_sync_reason === "string" && state.smb_sync_reason ? state.smb_sync_reason : undefined,
      smbSyncMessage: typeof state.smb_sync_message === "string" && state.smb_sync_message ? state.smb_sync_message : undefined,
      activeServerId: typeof state.active_server_id === "string" && state.active_server_id ? state.active_server_id : undefined,
      isLoading: Boolean(state.telemetry_loading),
    }
    return currentMetrics
  }

  const pollCycle = async () => {
    if (isPollInProgress) return
    if (typeof document !== "undefined" && document.hidden === true) {
      return
    }
    isPollInProgress = true
    try {
      const api = await getPyApi()
      if (!api) return
      const state = await api.get_state()
      if (!state) return

      const isOnline = Boolean(state.is_online)
      const now = Date.now()
      let powerChangedToOnline = false

      if (power === "rebooting") {
        if (!isOnline) {
          rebootSawOffline = true
        }
        if ((rebootSawOffline || now > rebootTimestamp + 10000) && isOnline) {
          rebootSawOffline = false
          setPower("online")
          powerChangedToOnline = true
        } else if (now > rebootTimestamp + 180000) {
          rebootSawOffline = false
          setPower(isOnline ? "online" : "offline")
        }
      } else if (power === "waking") {
        if (isOnline) {
          setPower("online")
          powerChangedToOnline = true
        } else if (now > wakeTimestamp + 90000) {
          setPower("offline")
        }
      } else {
        const prevPower = power
        const nextPower = isOnline ? "online" : "offline"
        setPower(nextPower)
        if (nextPower === "online" && (prevPower !== "online" || !hasEmittedInitialOnlineRefresh)) {
          hasEmittedInitialOnlineRefresh = true
          powerChangedToOnline = true
        }
      }

      // Selalu perbarui metrik dan sebarkan SETELAH status daya (online/offline) terselesaikan
      const updatedMetrics = parseStateToMetrics(state)
      notifyMetrics(updatedMetrics)

      if (powerChangedToOnline) {
        window.dispatchEvent(new CustomEvent("myserver:refresh"))
      }
    } catch (err) {
      console.warn("[RealApi] Metrics poll error:", err)
    } finally {
      isPollInProgress = false
      if (pendingImmediatePoll && metricsListeners.size > 0) {
        pendingImmediatePoll = false
        void pollCycle()
      } else {
        pendingImmediatePoll = false
        if (isPollingRunning && metricsListeners.size > 0) {
          if (typeof document === "undefined" || document.hidden !== true) {
            // Akselerasi interval saat waking/rebooting/offline (1000ms) agar respons online & metrik instan
            const interval = (power === "waking" || power === "rebooting" || power === "offline") ? 1000 : 2000
            pollTimeoutId = window.setTimeout(pollCycle, interval)
          }
        } else if (metricsListeners.size === 0) {
          isPollingRunning = false
        }
      }
    }
  }

  const startPolling = () => {
    if (!isPollingRunning) {
      isPollingRunning = true
      void pollCycle()
    }
  }

  const triggerPollNow = () => {
    if (pollTimeoutId !== undefined) {
      window.clearTimeout(pollTimeoutId)
      pollTimeoutId = undefined
    }
    if (isPollInProgress) {
      pendingImmediatePoll = true
      return
    }
    void pollCycle()
  }

  return {

    subscribeMetrics(onMetrics) {
      metricsListeners.add(onMetrics)
      onMetrics(currentMetrics)
      startPolling()

      const onVisChange = () => {
        if (!document.hidden) triggerPollNow()
      }
      window.addEventListener("focus", triggerPollNow)
      window.addEventListener("online", triggerPollNow)
      document.addEventListener("visibilitychange", onVisChange)
      window.addEventListener("myserver:refresh", triggerPollNow)

      return () => {
        metricsListeners.delete(onMetrics)
        window.removeEventListener("focus", triggerPollNow)
        window.removeEventListener("online", triggerPollNow)
        document.removeEventListener("visibilitychange", onVisChange)
        window.removeEventListener("myserver:refresh", triggerPollNow)
        if (metricsListeners.size === 0) {
          if (pollTimeoutId !== undefined) {
            window.clearTimeout(pollTimeoutId)
            pollTimeoutId = undefined
          }
          isPollingRunning = false
          pendingImmediatePoll = false
        }
      }
    },

    async refreshMetrics(): Promise<Metrics> {
      try {
        const api = await getPyApi()
        if (api && api.get_state) {
          const state = await api.get_state()
          if (state) {
            const isOnline = Boolean(state.is_online)
            if (isOnline && (power === "waking" || power === "rebooting" || power === "offline")) {
              setPower("online")
            } else if (!isOnline && power === "online") {
              setPower("offline")
            }
            const updated = parseStateToMetrics(state)
            notifyMetrics(updated)
            return updated
          }
        }
      } catch (err) {
        console.warn("[RealApi] refreshMetrics error:", err)
      }
      return currentMetrics
    },

    subscribePower(onPower) {

      powerListeners.add(onPower)

      onPower(power)

      return () => {

        powerListeners.delete(onPower)

      }

    },



    async reboot() {

      const prevPower = power
      rebootTimestamp = Date.now()
      rebootSawOffline = false
      setPower("rebooting")
      triggerPollNow()

      try {

        const api = await getPyApi()

        if (api && api.reboot) {

          const res = await api.reboot()
          assertCoreSuccess(res, "Gagal memulai ulang server.")

        }

      } catch (err) {
        if (power === "rebooting") setPower(prevPower)
        console.error("[RealApi] Reboot error:", err)
        throw new Error(extractErrorMessage(err, "Gagal memulai ulang server."))
      }

    },



    async shutdown() {

      try {

        const api = await getPyApi()

        if (api && api.shutdown) {

          const res = await api.shutdown()
          assertCoreSuccess(res, "Gagal mematikan server.")

        }

        setPower("offline")

      } catch (err) {
        console.error("[RealApi] Shutdown error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mematikan server."))
      }

    },



    async wakeOnLan(mac: string) {

      const prevPower = power
      wakeTimestamp = Date.now()
      setPower("waking")
      triggerPollNow()

      try {

        const api = await getPyApi()

        if (api && api.wake_on_lan) {

          const res = await api.wake_on_lan(mac)
          assertCoreSuccess(res, "Gagal mengirim paket Wake-on-LAN.")

        }

      } catch (err) {
        if (power === "waking") setPower(prevPower)
        console.error("[RealApi] Wake-on-LAN error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mengirim paket Wake-on-LAN."))
      }

    },



    async detectMac() {

      try {

        const api = await getPyApi()

        if (api && api.detect_mac) {

          const detected = await api.detect_mac()

          if (detected) {

            setDefaultMac(detected)

            return detected

          }

        }

      } catch (err) {

        console.warn("[RealApi] Detect MAC error:", err)

      }

      return ""

    },



    async listDrives() {

      try {

        const api = await getPyApi()

        if (api && api.list_drives) {

          const drives = await api.list_drives()

          if (Array.isArray(drives)) {

            currentDrives = drives

            return currentDrives

          }

        }

      } catch (err) {

        console.warn("[RealApi] List drives error:", err)

      }

      return currentDrives

    },



    async setAllMounted(mounted: boolean) {

      try {

        const api = await getPyApi()

        if (api && api.set_all_mounted) {

          const drives = await api.set_all_mounted(mounted)
          assertCoreSuccess(drives, "Gagal mengubah status partisi SMB.")

          if (Array.isArray(drives)) {

            currentDrives = drives

            return currentDrives

          }

        }

      } catch (err) {
        console.error("[RealApi] Set all mounted error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mengubah status partisi SMB."))
      }

      currentDrives = currentDrives.map((d) => ({ ...d, mounted }))

      return currentDrives

    },



    async loadSettings() {
      const maxAttempts = 6
      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        try {
          const s = await callCoreApi("load_settings", {})
          if (s && typeof s === "object" && s.status !== "error" && s.success !== false) {
            const cachedTheme = typeof window !== "undefined" ? localStorage.getItem("myserver_theme") : null
            const resolvedTheme = (s.theme === "light" || s.theme === "dark")
              ? s.theme
              : (cachedTheme === "light" || cachedTheme === "dark" ? cachedTheme : DEFAULT_SETTINGS.theme)
            currentSettings = {
              ...DEFAULT_SETTINGS,
              ...s,
              theme: resolvedTheme,
              explorerContextMenuEnabled: Boolean(s.explorerContextMenuEnabled),
              explorerHotkeyEnabled:
                s.explorerHotkeyEnabled !== undefined
                  ? Boolean(s.explorerHotkeyEnabled)
                  : DEFAULT_SETTINGS.explorerHotkeyEnabled,
            }
            return currentSettings
          }
        } catch (err) {
          console.warn(`[RealApi] Load settings error (attempt ${attempt}/${maxAttempts}):`, err)
        }
        if (attempt < maxAttempts) {
          await new Promise((r) => setTimeout(r, 300))
        }
      }
      return currentSettings
    },



    async saveSettings(settings: Settings) {

      try {

        const api = await getPyApi()

        if (api && api.save_settings) {

          const res = await api.save_settings(settings)
          assertCoreSuccess(res, "Gagal menyimpan pengaturan.")

        }

        currentSettings = settings

      } catch (err) {

        console.error("[RealApi] Save settings error:", err)

        throw new Error(extractErrorMessage(err, "Gagal menyimpan pengaturan."))

      }

    },

    async restartAsAdmin() {
      try {
        const api = await getPyApi()
        if (api && api.restart_as_admin) {
          const res = await api.restart_as_admin()
          if (res && typeof res.success === "boolean") return res
        }
      } catch (err) {
        console.error("[RealApi] Restart as admin error:", err)
        return { success: false, error: extractErrorMessage(err, "Gagal membuka ulang sebagai Administrator.") }
      }
      return { success: false, error: "Layanan backend tidak tersedia." }
    },

    async quit_app() {
      const api = await getPyApi()
      if (api && typeof api.quit_app === "function") {
        await api.quit_app()
        return
      }
      await callCoreApi("quit_app", {})
    },



    async createBackup() {

      try {

        const api = await getPyApi()

        if (api && api.create_backup) {

          const res = await api.create_backup()

          if (res && res.file) return res

        }

      } catch (err) {

        console.error("[RealApi] Create backup error:", err)

        throw new Error(extractErrorMessage(err, "Gagal membuat cadangan data."))

      }

      return { file: "" }

    },



    async restoreBackup() {

      try {

        const api = await getPyApi()

        if (api && api.restore_backup) {

          const res = await api.restore_backup()

          if (res && res.rollbackFile) return res

        }

      } catch (err) {

        console.error("[RealApi] Restore backup error:", err)

        throw new Error(extractErrorMessage(err, "Gagal memulihkan cadangan data."))

      }

      return { rollbackFile: "" }

    },



    async clearCache() {

      try {

        const api = await getPyApi()

        if (api && api.clear_cache) {

          const res = await api.clear_cache()

          if (res && typeof res.freedMb === "number") return res

        }

      } catch (err) {

        console.error("[RealApi] Clear cache error:", err)

        throw new Error(extractErrorMessage(err, "Gagal membersihkan cache browser."))

      }

      return { freedMb: 0 }

    },



    async checkForUpdate(): Promise<UpdateInfo> {

      try {

        const api = await getPyApi()

        if (api && api.check_for_update) {

          const res = await api.check_for_update()

          if (res) return res

        }

      } catch (err) {

        console.warn("[RealApi] Check for update error:", err)

        return {

          upToDate: true,

          checkFailed: true,

          version: APP_VERSION,

          warning: String(err instanceof Error ? err.message : err),

        }

      }

      return { upToDate: true, version: APP_VERSION }

    },



    async getPendingSyncRequests() {

      try {

        const api = await getPyApi()

        if (api && api.get_pending_sync_requests) {

          const count = await api.get_pending_sync_requests()

          syncRequests = Number(count || 0)

          return syncRequests

        }

      } catch (err) {

        console.warn("[RealApi] Get pending sync error:", err)

      }

      return syncRequests

    },



    async acceptSyncRequest() {

      try {

        const api = await getPyApi()

        if (api && api.accept_sync_request) {

          const res = await api.accept_sync_request()
          assertCoreSuccess(res, "Gagal menerima permintaan sinkronisasi.")

        }

        syncRequests = Math.max(0, syncRequests - 1)

      } catch (err) {

        console.error("[RealApi] Accept sync request error:", err)

        throw new Error(extractErrorMessage(err, "Gagal menerima permintaan sinkronisasi."))

      }

    },



    async saveMac(mac: string) {

      try {

        const api = await getPyApi()

        if (api && api.save_mac) {

          await api.save_mac(mac)

        }

      } catch (err) {

        console.error("[RealApi] Save MAC error:", err)

      }

    },



    async hideFlyout() {

      try {

        const api = await getPyApi()

        if (api && api.hide_flyout) {

          await api.hide_flyout()

        }

      } catch (err) {

        console.warn("[RealApi] Hide flyout error:", err)

      }

    },

    async hideWindow() {
      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          await invoke("hide_window")
          return
        } catch (err) {
          console.warn("[RealApi] hideWindow invoke error:", err)
        }
      }
      try {
        const api = await getPyApi()
        if (api && typeof api.hide_flyout === "function") {
          await api.hide_flyout()
        }
      } catch (err) {
        console.warn("[RealApi] hideWindow fallback error:", err)
      }
    },

    async startDrag() {
      const invoke = getTauriInvoke()
      if (!invoke) return
      try {
        await invoke("start_drag")
      } catch (err) {
        console.warn("[RealApi] startDrag error:", err)
      }
    },

    async setWizardMode(active: boolean, width?: number, height?: number) {
      const invoke = getTauriInvoke()
      if (!invoke) return
      try {
        await invoke("set_wizard_mode", {
          active,
          width: typeof width === "number" ? width : null,
          height: typeof height === "number" ? height : null,
        })
      } catch (err) {
        console.warn("[RealApi] setWizardMode error:", err)
      }
    },

    async minimizeWindow() {

      try {

        const api = await getPyApi()

        if (api && api.minimize) {

          await api.minimize()

        }

      } catch (err) {

        console.warn("[RealApi] Minimize window error:", err)

      }

    },



    async probeUrl(url: string) {
      try {
        const res = await callCoreApi("probe_url", { url })
        if (res && typeof res === "object") {
          return res
        }
      } catch (err) {
        console.warn("[RealApi] probeUrl error:", err)
      }
      return { reachable: false, latency_ms: -1, url }
    },

    async getActivityLog() {
      try {
        const api = await getPyApi()
        if (api && api.get_activity_log) {
          const res = await api.get_activity_log({})
          return res || { lines: [] }
        }
      } catch (err) {
        console.warn('[RealApi] getActivityLog error:', err)
      }
      return { lines: [] }
    },

    async openUrl(url: string, title?: string) {
      // Zima Client v2.3.5 probeDashboard check: Verifikasi target tanpa memblokir pembukaan
      try {
        const probe = await this.probeUrl(url)
        if (probe && probe.reachable === false) {
          console.warn(`[RealApi] Probe check: target port offline/closed (${probe.error || 'Offline'}), melanjutkan peluncuran jendela...`)
        }
      } catch (err: any) {
        console.warn('[RealApi] Probe check warning:', err)
      }

      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          await invoke("open_app_window", { url, title: title || "" })
          return
        } catch (err) {
          console.warn("[RealApi] Tauri open_app_window error:", extractErrorMessage(err, "Gagal membuka jendela aplikasi"))
          await this.openExternalBrowser(url)
          return
        }
      }

      let launched = false
      try {
        await callCoreApi("open_url", { url, title: title || "" })
        launched = true
      } catch (err) {
        console.warn("[RealApi] Core API open_url error:", extractErrorMessage(err, "Gagal membuka URL"))
      }

      if (!launched) {
        try {
          await this.openExternalBrowser(url)
        } catch (browserErr) {
          console.warn('[RealApi] Fallback browser error:', browserErr)
        }
      }
    },

    async openExternalBrowser(url: string) {
      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          await invoke("open_in_browser", { url })
          return
        } catch (err) {
          console.warn("[RealApi] Tauri open_in_browser error:", extractErrorMessage(err, "Gagal membuka browser"))
          return
        }
      }

      try {
        await callCoreApi("open_external_browser", { url })
      } catch (err) {
        console.warn("[RealApi] openExternalBrowser error:", extractErrorMessage(err, "Gagal membuka browser"))
      }
    },

    async syncInstaBoxVm(params: { apiKey: string; machineId?: string; vmName?: string; vmId?: string; scope?: "server" | "local"; serverId?: string }) {
      try {
        const res = await callCoreApi("instabox/sync", params)
        if (res && typeof res === "object") return res
      } catch (err) {
        console.warn("[RealApi] syncInstaBoxVm error:", err)
        return { success: false, error: extractErrorMessage(err, "Core service unreachable") }
      }
      return { success: false, error: "Core service unreachable" }
    },

    async smartResetInstaBox(params: { apiKey?: string; machineId?: string; vmId?: string; scope?: "server" | "local"; serverId?: string }) {
      try {
        const res = await callCoreApi("instabox/smart_reset", params)
        if (res && typeof res === "object") return res
      } catch (err) {
        console.warn("[RealApi] smartResetInstaBox error:", err)
        return { success: false, error: extractErrorMessage(err, "Core service unreachable") }
      }
      return { success: false, error: "Core service unreachable" }
    },

    async wakeInstaBoxVm(params: { apiKey?: string; machineId?: string; vmId?: string; scope?: "server" | "local"; serverId?: string }) {
      try {
        const res = await callCoreApi("instabox/wake", params)
        if (res && typeof res === "object") return res
      } catch (err) {
        console.warn("[RealApi] wakeInstaBoxVm error:", err)
        return { success: false, error: extractErrorMessage(err, "Core service unreachable") }
      }
      return { success: false, error: "Core service unreachable" }
    },

    async pauseInstaBoxVm(params: { apiKey?: string; machineId?: string; vmId?: string; scope?: "server" | "local"; serverId?: string }) {
      try {
        const res = await callCoreApi("instabox/pause", params)
        if (res && typeof res === "object") return res
      } catch (err) {
        console.warn("[RealApi] pauseInstaBoxVm error:", err)
        return { success: false, error: extractErrorMessage(err, "Core service unreachable") }
      }
      return { success: false, error: "Core service unreachable" }
    },

    async loadVms() {
      try {
        const res = await callCoreApi("vms/load", {})
        if (res?.status === "error" || res?.success === false || !Array.isArray(res?.vms)) {
          throw new Error(extractErrorMessage(res?.message || res?.error || res, "Gagal memuat daftar VM"))
        }
        return res.vms
      } catch (err) {
        console.warn("[RealApi] loadVms error:", err)
        throw new Error(extractErrorMessage(err, "Gagal memuat daftar VM"))
      }
    },

    async saveVms(vms: any[]) {
      try {
        const res = await callCoreApi("vms/save", { vms })
        if (!res || res?.status === "error" || res?.success === false) {
          throw new Error(extractErrorMessage(res?.message || res?.error || res, "Gagal menyimpan daftar VM"))
        }
        return res
      } catch (err) {
        console.warn("[RealApi] saveVms error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menyimpan daftar VM"))
      }
    },

    async updateVm(vmId: string, updates: any, serverId?: string) {
      try {
        const res = await callCoreApi("vms/update", { vmId, vm: updates, serverId })
        if (!res || res?.status === "error" || res?.success === false) {
          throw new Error(extractErrorMessage(res?.message || res?.error || res, "Gagal memperbarui VM"))
        }
        return res
      } catch (err) {
        console.warn("[RealApi] updateVm error:", err)
        throw new Error(extractErrorMessage(err, "Gagal memperbarui VM"))
      }
    },

    async deleteVm(vmId: string, scope?: string, serverId?: string) {
      try {
        const res = await callCoreApi("vms/delete", { vmId, scope, serverId })
        if (!res || res?.status === "error" || res?.success === false) {
          throw new Error(extractErrorMessage(res?.message || res?.error || res, "Gagal menghapus VM"))
        }
        return res
      } catch (err) {
        console.warn("[RealApi] deleteVm error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menghapus VM"))
      }
    },

    async migrateVm(vmId: string, targetScope: "server" | "local", vm?: Partial<VirtualMachine>) {
      const payload = { vmId, targetScope, vm_id: vmId, target_scope: targetScope, ...(vm ? { vm } : {}) }
      try {
        return await callCoreApi("vms/migrate", payload)
      } catch (err: any) {
        console.warn("[RealApi] migrateVm error:", err)
        const msg = extractErrorMessage(err, "")
        return {
          status: "error",
          success: false,
          ...(msg ? { message: msg } : {}),
        }
      }
    },

    async openSshTerminal(params?: { host?: string; user?: string; port?: number; serverId?: string; saveSshUser?: boolean }) {
      try {
        const res = await callCoreApi("server/ssh_terminal", params || {})
        if (res && typeof res === "object") return res
      } catch (err) {
        console.warn("[RealApi] openSshTerminal error:", err)
        return { status: "error", success: false, message: extractErrorMessage(err, "Gagal membuka terminal SSH") }
      }
      return { status: "error", success: false, message: "Gagal membuka terminal SSH" }
    },

    async triggerBackendAction(
      action: "install" | "update",
      serverId?: string,
      options?: {
        source?: BackendDeploySource
        sshHost?: string
        sshPort?: number
        sshUser?: string
        sshPassword?: string
      },
    ) {
      const payload: Record<string, unknown> = { action, serverId }
      if (options?.source) payload.source = options.source
      if (options?.sshHost) payload.sshHost = options.sshHost
      if (typeof options?.sshPort === "number" && Number.isFinite(options.sshPort)) {
        payload.sshPort = options.sshPort
      }
      if (options?.sshUser) payload.sshUser = options.sshUser
      if (options?.sshPassword) payload.sshPassword = options.sshPassword

      try {
        const res = await callCoreApi("server/backend_action", payload)
        if (res && typeof res === "object") {
          return res
        }
      } catch (err) {
        const msg = extractErrorMessage(err, "Gagal memproses aksi backend")
        console.warn("[RealApi] triggerBackendAction error:", msg)
        return { success: false, status: "error", message: msg }
      }
      return { success: false, status: "error", message: "API tidak tersedia" }
    },

    async getBackendStatus(serverId?: string) {
      try {
        const res = await callCoreApi("server/backend_status", { serverId })
        if (res && typeof res === "object") {
          return res
        }
      } catch (err) {
        console.warn("[RealApi] getBackendStatus error:", extractErrorMessage(err, "Gagal memeriksa status backend"))
      }
      return { online: false, version: "", latestVersion: "" }
    },

    async openVmWindow(vmId: string, title: string, url: string) {
      try {
        await callCoreApi("vm/open_window", { vmId, title, url })
        return
      } catch (err) {
        console.warn("[RealApi] openVmWindow error:", err)
      }
      await this.openUrl(url, title)
    },

    async openFileExplorer(): Promise<ExplorerOpenResult> {
      try {
        const api = await getPyApi()
        if (api && api.open_file_explorer) {
          const res = await api.open_file_explorer()
          return normalizeExplorerOpenResult(res)
        }
        return { success: false, error: "Core API unavailable" }
      } catch (err) {
        const errMsg = extractErrorMessage(err, "Operasi gagal")
        console.error("[RealApi] Open File Explorer error:", err)
        return { success: false, error: errMsg }
      }
    },

    async openZimaFileManager() {
      try {
        const api = await getPyApi()
        if (api && api.open_zima_file_manager) {
          await api.open_zima_file_manager()
        }
      } catch (err) {
        console.error("[RealApi] Open Zima File Manager error:", err)
      }
    },

    async openBackendFileManager() {
      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          await invoke("open_backend_window")
          return { success: true, url: "tauri://backend-window" }
        } catch (err) {
          const errMsg = extractErrorMessage(err, "Gagal membuka jendela Backend native.")
          console.error("[RealApi] open_backend_window error:", errMsg)
          return { success: false, error: errMsg }
        }
      }
      return {
        success: false,
        error: "Jendela Backend native hanya tersedia di aplikasi Desktop Tauri.",
      }
    },

    async getBackendProfiles() {
      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          const res = await invoke("sync_backend_profiles")
          if (res && typeof res === "object") return res as any
        } catch (err) {
          console.warn("[RealApi] sync_backend_profiles error:", err)
        }
      }
      try {
        const res = await callCoreApi("backend/profiles", {})
        if (res && typeof res === "object") return res as any
      } catch (err) {
        console.warn("[RealApi] backend/profiles error:", err)
      }
      return null
    },

    async resolveActiveBackendRoute(forceLeaveLan?: boolean) {
      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          const res = await invoke("resolve_active_backend_route", {
            forceLeaveLan: Boolean(forceLeaveLan),
          })
          if (res && typeof res === "object") return res as any
        } catch (err) {
          console.warn("[RealApi] resolve_active_backend_route error:", err)
        }
      }
      return null
    },

    async updateBackendRouteConfig(payload: BackendRouteConfigPayload) {
      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          const res = await invoke("update_backend_route_config", { payload })
          if (res && typeof res === "object") return res as any
        } catch (err) {
          const errMsg = extractErrorMessage(err, "Gagal memperbarui rute Backend.")
          throw new Error(errMsg)
        }
      }
      const res = await callCoreApi("backend/config", payload)
      if (res && typeof res === "object" && (res as any).success === false) {
        throw new Error(String((res as any).error || "Gagal memperbarui rute Backend."))
      }
      return (res && typeof res === "object" ? res : null) as any
    },

    async getFileManagerSource(): Promise<FileManagerSourceStatus> {
      try {
        const res = await callCoreApi("smb/source", { action: "get" })
        if (res && typeof res === "object") {
          return res as FileManagerSourceStatus
        }
      } catch (err) {
        console.warn("[RealApi] getFileManagerSource error:", err)
      }
      return { success: false, source: "zimaos", hasCredentials: false }
    },

    async configureFileManagerSource(payload: FileManagerSourcePayload): Promise<FileManagerSourceStatus> {
      try {
        const res = await callCoreApi("smb/source", { action: "set", ...payload })
        if (res && typeof res === "object") {
          if ((res as FileManagerSourceStatus).success !== false) {
            notifyBackendProxyChanged(false)
          }
          return res as FileManagerSourceStatus
        }
      } catch (err) {
        console.warn("[RealApi] configureFileManagerSource error:", err)
        return {
          success: false,
          source: payload.source || "zimaos",
          error: extractErrorMessage(err, "Gagal mengonfigurasi sumber file"),
        }
      }
      return {
        success: false,
        source: payload.source || "zimaos",
        error: "Core API unavailable",
      }
    },

    async openFileManager(): Promise<ExplorerOpenResult> {
      try {
        const api = await getPyApi()
        if (api && api.open_file_manager) {
          const res = await api.open_file_manager()
          if (res && typeof res === "object" && (res as any).success !== false && (res as any).target === "backend" && (res as any).native_tauri && getTauriInvoke()) {
            const nativeRes = await this.openBackendFileManager?.()
            return normalizeExplorerOpenResult(nativeRes ?? { success: true })
          }
          return normalizeExplorerOpenResult(res)
        }
        return { success: false, error: "Core API unavailable" }
      } catch (err) {
        const errMsg = extractErrorMessage(err, "Operasi gagal")
        console.error("[RealApi] Open File Manager error:", err)
        return { success: false, error: errMsg }
      }
    },

    async openPeerDrop() {

      try {

        const api = await getPyApi()

        if (api && api.open_peerdrop) {

          await api.open_peerdrop()

        }

      } catch (err) {

        console.error("[RealApi] Open PeerDrop error:", err)

      }

    },



    async openUnc(): Promise<ExplorerOpenResult> {
      try {
        const api = await getPyApi()
        if (api && api.open_unc) {
          const res = await api.open_unc()
          return normalizeExplorerOpenResult(res)
        }
        return { success: false, error: "Core API unavailable" }
      } catch (err) {
        const errMsg = extractErrorMessage(err, "Operasi gagal")
        console.error("[RealApi] Open UNC error:", err)
        return { success: false, error: errMsg }
      }
    },

    async openDrive(letter: string): Promise<ExplorerOpenResult> {
      try {
        const api = await getPyApi()
        if (api && api.open_drive) {
          const res = await api.open_drive(letter)
          return normalizeExplorerOpenResult(res)
        }
        return { success: false, error: "Core API unavailable" }
      } catch (err) {
        const errMsg = extractErrorMessage(err, "Operasi gagal")
        console.error("[RealApi] Open drive error:", err)
        return { success: false, error: errMsg }
      }
    },

    async openLogFile() {

      try {

        const api = await getPyApi()

        if (api && api.open_log_file) {

          await api.open_log_file()

        }

      } catch (err) {

        console.error("[RealApi] Open log file error:", err)

      }

    },



    async openLogFolder() {

      try {

        const api = await getPyApi()

        if (api && api.open_log_folder) {

          await api.open_log_folder()

        }

      } catch (err) {

        console.error("[RealApi] Open log folder error:", err)

      }

    },

    async copyLogToClipboard() {
      try {
        const api = await getPyApi()
        if (api && api.copy_log) {
          const res = await api.copy_log()
          if (res?.log && typeof navigator !== "undefined" && navigator.clipboard) {
            try {
              await navigator.clipboard.writeText(res.log)
            } catch {}
          }
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] Copy log error:", err)
      }
      return { success: false }
    },

    async saveLogToFile() {
      try {
        const api = await getPyApi()
        if (api && api.save_log_as) {
          const res = await api.save_log_as()
          return res || { success: false }
        }
      } catch (err) {
        console.error("[RealApi] Save log error:", err)
      }
      return { success: false }
    },

    async getLogDirectory() {
      try {
        const api = await getPyApi()
        if (api && api.get_log_directory) {
          const res = await api.get_log_directory()
          if (res) return res
        }
      } catch (err) {
        console.error("[RealApi] Get log directory error:", err)
      }
      return { logDirectory: "", defaultDirectory: "", isCustom: false }
    },

    async chooseLogFolder() {
      try {
        const api = await getPyApi()
        if (api && api.choose_log_folder) {
          const res = await api.choose_log_folder()
          return res || { success: false }
        }
      } catch (err) {
        console.error("[RealApi] Choose log folder error:", err)
      }
      return { success: false, error: "Gagal memilih folder log" }
    },

    async resetLogDirectory() {
      try {
        const api = await getPyApi()
        if (api && api.reset_log_directory) {
          const res = await api.reset_log_directory()
          return res || { success: false }
        }
      } catch (err) {
        console.error("[RealApi] Reset log directory error:", err)
      }
      return { success: false, error: "Gagal me-reset folder log" }
    },



    async getServerDetails() {

      try {

        const api = await getPyApi()

        if (api && api.get_server_details) {

          const details = await api.get_server_details()

          if (details) {
            return {
              ...details,
              isAdmin: details.isAdmin !== undefined ? Boolean(details.isAdmin) : Boolean(currentMetrics.isAdmin),
              appVersion: details.appVersion || APP_VERSION,
              appChannel: details.appChannel || APP_CHANNEL,
            }
          }

        }

      } catch (err) {

        console.warn("[RealApi] Get server details error:", err)

      }

      return {

        serverName: "Menghubungkan...",

        activeRoute: "auto",

        routes: [],

        activeProfile: "–",

        profiles: [],

        uptimeStr: "–",

        isAdmin: false,
        appVersion: APP_VERSION,
        appChannel: APP_CHANNEL,

      }

    },



    async switchRoute(routeId: string) {
      currentMetrics = {
        ...currentMetrics,
        speedDownBps: 0,
        speedUpBps: 0,
        speedDownStr: "0 B/s",
        speedUpStr: "0 B/s",
        isAdmin: false,
        storagePartitions: undefined,
      }
      notifyMetrics(currentMetrics)
      try {
        const api = await getPyApi()
        if (api && api.switch_route) {
          const res = await api.switch_route(routeId)
          if (res?.status === "error" || res?.success === false) {
            throw new Error(extractErrorMessage(res?.message || res?.error || res, "Gagal mengalihkan rute koneksi."))
          }
          triggerPollNow()
          notifyBackendProxyChanged(true)
          if (res) return res
        }
      } catch (err) {
        console.error("[RealApi] Switch route error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mengalihkan rute koneksi."))
      }
      triggerPollNow()
      return this.getServerDetails()
    },

    async switchProfile(profileName: string) {
      currentMetrics = {
        ...currentMetrics,
        isAdmin: false,
        storagePartitions: undefined,
      }
      notifyMetrics(currentMetrics)
      try {
        const api = await getPyApi()
        if (api && api.switch_profile) {
          const res = await api.switch_profile(profileName)
          if (res?.status === "error" || res?.success === false) {
            throw new Error(extractErrorMessage(res?.message || res?.error || res, "Gagal mengganti profil akun."))
          }
          triggerPollNow()
          if (res) return res
        }
      } catch (err) {
        console.error("[RealApi] Switch profile error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mengganti profil akun."))
      }
      triggerPollNow()
      return this.getServerDetails()
    },



    async listWebApps(): Promise<WebApp[]> {

      try {

        const api = await getPyApi()

        if (api && api.list_web_apps) {

          const list = await api.list_web_apps()

          if (Array.isArray(list)) return list

        }

      } catch (err) {

        console.warn("[RealApi] List web apps error:", err)

      }

      return []

    },



    async addWebApp(name: string, url: string): Promise<WebApp[]> {

      try {

        const api = await getPyApi()

        if (api && api.add_web_app) {

          const list = await api.add_web_app({ name, url, args: [name, url] })

          if (Array.isArray(list)) return list

        }

      } catch (err) {

        console.error("[RealApi] Add web app error:", err)

        throw new Error(extractErrorMessage(err, "Gagal menambahkan Web App."))

      }

      return this.listWebApps()

    },



    async deleteWebApp(appId: string): Promise<WebApp[]> {

      try {

        const api = await getPyApi()

        if (api && api.delete_web_app) {

          const list = await api.delete_web_app(appId)

          if (Array.isArray(list)) return list

        }

      } catch (err) {

        console.error("[RealApi] Delete web app error:", err)

        throw new Error(extractErrorMessage(err, "Gagal menghapus Web App."))

      }

      return this.listWebApps()

    },



    async switchServer(serverId: string): Promise<ServerDetails> {
      currentMetrics = {
        ...currentMetrics,
        speedDownBps: 0,
        speedUpBps: 0,
        speedDownStr: "0 B/s",
        speedUpStr: "0 B/s",
        isAdmin: false,
        storagePartitions: undefined,
      }
      notifyMetrics(currentMetrics)
      try {
        const api = await getPyApi()
        if (api && api.switch_server) {
          const res = await api.switch_server(serverId)
          if (res?.status === "error" || res?.success === false) {
            throw new Error(extractErrorMessage(res?.message || res?.error || res, "Gagal mengganti server."))
          }
          triggerPollNow()
          notifyBackendProxyChanged(true)
          if (res) return res
        }
      } catch (err) {
        console.error("[RealApi] Switch server error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mengganti server."))
      }
      triggerPollNow()
      return this.getServerDetails()
    },



    async saveRoute(data: { serverId?: string; id?: string; name: string; url: string }): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.save_route) {
          const res = await api.save_route(data)
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
          return res
        }
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

    async removeRoute(data: { serverId?: string; id?: string; routeId?: string }): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.remove_route) {
          const res = await api.remove_route(data)
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
          return res
        }
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

    async saveProfile(data: { serverId?: string; profileName: string; username?: string; password?: string; oldProfileName?: string }): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.save_profile) return await api.save_profile(data)
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

    async removeProfile(data: { serverId?: string; profileName: string }): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.remove_profile) return await api.remove_profile(data)
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

    async saveServer(data: { id?: string; name: string; url: string; username?: string; password?: string; zerotierNetworkId?: string; zerotierVirtualIp?: string }): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.save_server) {
          const res = await api.save_server(data)
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
          return res
        }
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

    async removeServer(data: { id?: string; serverId?: string }): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.remove_server) {
          const res = await api.remove_server(data)
          if (res && res.success !== false && res.status !== "error") notifyBackendProxyChanged(true)
          return res
        }
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

    async joinZeroTierNetwork(networkId: string): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.join_zerotier_network) return await api.join_zerotier_network({ networkId })
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

    async leaveZeroTierNetwork(networkId: string): Promise<any> {
      try {
        const api = await getPyApi()
        if (api && api.leave_zerotier_network) return await api.leave_zerotier_network({ networkId })
        return { success: false, message: "API tidak tersedia" }
      } catch (err: any) {
        return { success: false, message: extractErrorMessage(err, "Operasi gagal") }
      }
    },

        async addServer(): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.add_server) {
          const res = await api.add_server()
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
        }

      } catch (err) {

        console.error("[RealApi] Add server error:", err)

      }

    },



    async editServer(serverId: string): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.edit_server) {
          const res = await api.edit_server(serverId)
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
        }

      } catch (err) {

        console.error("[RealApi] Edit server error:", err)

      }

    },



    async deleteServer(serverId: string): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.delete_server) {
          const res = await api.delete_server(serverId)
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
        }

      } catch (err) {

        console.error("[RealApi] Delete server error:", err)

      }

    },



    async addRoute(): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.add_route) {
          const res = await api.add_route()
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
        }

      } catch (err) {

        console.error("[RealApi] Add route error:", err)

      }

    },



    async editRoute(routeId: string): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.edit_route) {
          const res = await api.edit_route(routeId)
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
        }

      } catch (err) {

        console.error("[RealApi] Edit route error:", err)

      }

    },



    async deleteRoute(routeId: string): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.delete_route) {
          const res = await api.delete_route(routeId)
          if (res?.success !== false && res?.status !== "error") notifyBackendProxyChanged(true)
        }

      } catch (err) {

        console.error("[RealApi] Delete route error:", err)

      }

    },



    async addProfile(): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.add_profile) await api.add_profile()

      } catch (err) {

        console.error("[RealApi] Add profile error:", err)

      }

    },



    async editProfile(profileName: string): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.edit_profile) await api.edit_profile(profileName)

      } catch (err) {

        console.error("[RealApi] Edit profile error:", err)

      }

    },



    async deleteProfile(profileName: string): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.delete_profile) await api.delete_profile(profileName)

      } catch (err) {

        console.error("[RealApi] Delete profile error:", err)

      }

    },



    async configCredentials(): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.config_credentials) await api.config_credentials()

      } catch (err) {

        console.error("[RealApi] Config credentials error:", err)

      }

    },




    // =========================================================================
    // SYNTCHING & BACKUP FULL IMPLEMENTATION
    // =========================================================================

    async getSyncthingConfig(): Promise<SyncthingConfigData> {
      try {
        const api = await getPyApi()
        if (api && api.get_syncthing_config) {
          const res = await api.get_syncthing_config()
          if (res && res.server) return res
        }
      } catch (err) {
        console.warn("[RealApi] getSyncthingConfig error:", err)
      }
      return this.getSyncthingApiKeys()
    },

    async saveSyncthingServerRoute(payload: {
      route_mode?: string
      lan_mode?: string
      lan_ip?: string
      lan_port?: string
      lan_https?: boolean
      remote_ip?: string
      remote_port?: string
      remote_https?: boolean
      wan_url?: string
      wan_port?: string
      wan_https?: boolean
      api_key?: string
    }) {
      try {
        const res = await callCoreApi("save_syncthing_server_route", {
          ...payload,
          ...(payload?.remote_ip !== undefined ? { remote_ip: payload.remote_ip } : {}),
          ...(payload?.remote_port !== undefined ? { remote_port: payload.remote_port } : {}),
          ...(payload?.remote_https !== undefined ? { remote_https: payload.remote_https } : {}),
        })
        return res || { success: true }
      } catch (err) {
        console.error(
          "[RealApi] saveSyncthingServerRoute error:",
          extractErrorMessage(err, "Failed to save route"),
        )
        throw new Error(extractErrorMessage(err, "Gagal menyimpan rute server."))
      }
    },

    async saveSyncthingLocalConfig(payload: any) {
      try {
        const api = await getPyApi()
        if (api && api.save_syncthing_local_config) {
          const res = await api.save_syncthing_local_config(payload)
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] saveSyncthingLocalConfig error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menyimpan konfigurasi lokal."))
      }
      return { success: true }
    },

    async testSyncthingTarget(url: string, use_https?: boolean) {
      try {
        const api = await getPyApi()
        if (api && api.test_syncthing_target) {
          const res = await api.test_syncthing_target({ url, use_https })
          if (res) return res
        }
      } catch (err) {
        console.warn("[RealApi] testSyncthingTarget error:", err)
      }
      return { success: false, online: false, latency_ms: 0, message: "Koneksi gagal" }
    },

    async getSyncthingApiKeys(): Promise<SyncthingConfigData> {
      try {
        const api = await getPyApi()
        if (api && api.get_syncthing_api_keys) {
          const res = await api.get_syncthing_api_keys()
          if (res && res.local) return res
        }
      } catch (err) {
        console.warn("[RealApi] getSyncthingApiKeys error:", err)
      }
      return {
        local: { port: "8384", api_key: "" },
        server: { server_name: "Server", port: "8384", api_key: "" }
      }
    },

    async saveSyncthingApiKeys(payload: {
      target?: "local" | "server" | "both"
      local_port?: string
      local_api_key?: string
      server_port?: string
      server_api_key?: string
    }) {
      try {
        const api = await getPyApi()
        if (api && api.save_syncthing_api_keys) {
          const res = await api.save_syncthing_api_keys(payload)
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] saveSyncthingApiKeys error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menyimpan konfigurasi API Key."))
      }
      return { success: true }
    },

    async dialogConfigureLocalSyncthing() {
      try {
        const api = await getPyApi()
        if (api && api.dialog_configure_local_syncthing) {
          const res = await api.dialog_configure_local_syncthing()
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] dialogConfigureLocalSyncthing error:", err)
        return { success: false, error: extractErrorMessage(err, "Gagal membuka dialog konfigurasi Syncthing.") }
      }
      return { success: false, error: "Core service API tidak tersedia." }
    },

    async dialogConfigureServerSyncthing() {
      try {
        const api = await getPyApi()
        if (api && api.dialog_configure_server_syncthing) {
          const res = await api.dialog_configure_server_syncthing()
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] dialogConfigureServerSyncthing error:", err)
        return { success: false, error: extractErrorMessage(err, "Gagal membuka dialog konfigurasi Syncthing.") }
      }
      return { success: false, error: "Core service API tidak tersedia." }
    },

    async getSyncthingFullStatus(): Promise<SyncthingFullStatus> {
      try {
        const api = await getPyApi()
        if (api && api.get_syncthing_full_status) {
          const res = await api.get_syncthing_full_status()
          if (res && res.local) return res
        }
      } catch (err) {
        console.warn("[RealApi] getSyncthingFullStatus error:", err)
      }
      return {
        local: {
          online: false,
          device_id: "",
          devices: [],
          folders: [],
          pending_devices: {},
          metrics: { active: false, direction: "none", percentage: 100, completed_files: 0, total_files: 0, errors: 0, in_speed: "0 B/s", out_speed: "0 B/s", state: "Idle" }
        },
        server: {
          online: false,
          device_id: "",
          devices: [],
          folders: [],
          pending_devices: {},
          metrics: { active: false, direction: "none", percentage: 100, completed_files: 0, total_files: 0, errors: 0, in_speed: "0 B/s", out_speed: "0 B/s", state: "Idle" }
        },
        daemon: { running: false, port: "8384", has_binary: false, binary_path: "" },
        paired: false,
        last_update: 0
      }
    },

    async pairLaptopAndServer(): Promise<{ success: boolean; local_id?: string; server_id?: string; error?: string }> {
      try {
        const api = await getPyApi()
        if (api && api.pair_laptop_and_server) {
          const res = await api.pair_laptop_and_server()
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] pairLaptopAndServer error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menghubungkan laptop dan server."))
      }
      return { success: false, error: "Backend API tidak tersedia" }
    },

    async getSyncthingTasks(): Promise<SyncthingFolderTask[]> {
      try {
        const api = await getPyApi()
        if (api && api.get_syncthing_tasks) {
          const res = await api.get_syncthing_tasks()
          if (Array.isArray(res)) return res
        }
      } catch (err) {
        console.warn("[RealApi] getSyncthingTasks error:", err)
      }
      return []
    },

    async chooseFolder(title?: string) {
      try {
        const api = await getPyApi()
        if (api && api.choose_folder) {
          const res = await api.choose_folder({ title: title || "" })
          return res || { success: true, path: "" }
        }
      } catch (err) {
        console.warn("[RealApi] chooseFolder error:", err)
      }
      return { success: false, path: "" }
    },

    async createSyncTask(payload?: { folder_path?: string; task_label?: string; server_path?: string; sync_mode?: string; target_server_id?: string }) {
      try {
        const api = await getPyApi()
        if (api && api.create_sync_task) {
          const res = await api.create_sync_task(payload || {})
          return res || { success: true }
        }
      } catch (err: any) {
        console.error("[RealApi] createSyncTask error:", err)
        const msg = extractErrorMessage(err, "Gagal membuat jalur backup.")
        return { success: false, error: msg }
      }
      return { success: false, error: "Backend API tidak tersedia" }
    },

    async deleteSyncTask(folderId: string) {
      try {
        const api = await getPyApi()
        if (api && api.delete_sync_task) {
          const res = await api.delete_sync_task({ folder_id: folderId })
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] deleteSyncTask error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menghapus jalur backup."))
      }
      return { success: true }
    },

    async setTaskPaused(folderId: string, paused: boolean) {
      try {
        const api = await getPyApi()
        if (api && api.set_task_paused) {
          const res = await api.set_task_paused({ folder_id: folderId, paused })
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] setTaskPaused error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mengubah status pause."))
      }
      return { success: true }
    },

    async rescanTask(folderId?: string) {
      try {
        const api = await getPyApi()
        if (api && api.rescan_task) {
          const res = await api.rescan_task({ folder_id: folderId || "" })
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] rescanTask error:", err)
        throw new Error(extractErrorMessage(err, "Gagal memindai folder."))
      }
      return { success: true }
    },

    async openTaskFolder(pathOrId: string) {
      try {
        const api = await getPyApi()
        if (api && api.open_task_folder) {
          const res = await api.open_task_folder({ path: pathOrId, folder_id: pathOrId })
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] openTaskFolder error:", err)
        throw new Error(extractErrorMessage(err, "Gagal membuka folder di File Explorer."))
      }
      return { success: true }
    },

    async getMyDeviceIds() {
      try {
        const api = await getPyApi()
        if (api && api.get_my_device_ids) {
          const res = await api.get_my_device_ids()
          if (res) return res
        }
      } catch (err) {
        console.warn("[RealApi] getMyDeviceIds error:", err)
      }
      return { local_id: "", server_id: "" }
    },

    async addSyncthingDevice(deviceId: string, name: string, target?: "local" | "server" | "both") {
      try {
        const api = await getPyApi()
        if (api && api.add_syncthing_device) {
          const res = await api.add_syncthing_device({ device_id: deviceId, name, target: target || "local" })
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] addSyncthingDevice error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menambahkan perangkat."))
      }
      return { success: true }
    },

    async removeSyncthingDevice(deviceId: string, target?: "local" | "server" | "both") {
      try {
        const api = await getPyApi()
        if (api && api.remove_syncthing_device) {
          const res = await api.remove_syncthing_device({ device_id: deviceId, target: target || "local" })
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] removeSyncthingDevice error:", err)
        throw new Error(extractErrorMessage(err, "Gagal menghapus perangkat."))
      }
      return { success: true }
    },

    async setSyncthingDeviceAutoAccept(deviceId: string, autoAccept: boolean, target?: "local" | "server" | "both") {
      return await callCoreApi("syncthing/set_device_auto_accept", {
        device_id: deviceId,
        auto_accept: autoAccept,
        target: target || "local",
      })
    },

    async disableAllSyncthingAutoAccept(target?: "local" | "server" | "both") {
      return await callCoreApi("syncthing/disable_all_auto_accept", {
        target: target || "both",
      })
    },

    async acceptSyncthingPendingFolder(payload: { target: "local" | "server"; folder_id: string; device_id: string; label?: string; path: string; type?: string; versioning?: string }) {
      return await callCoreApi("syncthing/accept_pending_folder", payload)
    },

    async dismissSyncthingPendingFolder(folderId: string, deviceId?: string, target?: "local" | "server") {
      return await callCoreApi("syncthing/dismiss_pending_folder", {
        folder_id: folderId,
        device_id: deviceId || "",
        target: target || "local",
      })
    },

    async updateSyncthingFolder(payload: {
      target: "local" | "server"
      folder_id: string
      label?: string
      path?: string
      type?: string
      devices?: string[]
      paused?: boolean
      versioning?: string
      ignore_perms?: boolean
      fs_watcher_enabled?: boolean
      rescan_interval_s?: number
      ignore_delete?: boolean
      min_disk_free_pct?: number
      order?: string
    }) {
      return await callCoreApi("syncthing/update_folder", payload)
    },

    async updateSyncthingDevice(payload: {
      target: "local" | "server"
      device_id: string
      name?: string
      paused?: boolean
      auto_accept?: boolean
      introducer?: boolean
      compression?: string
      max_recv_kbps?: number
      max_send_kbps?: number
      addresses?: string[] | string
    }) {
      return await callCoreApi("syncthing/update_device", payload)
    },

    async getSyncthingOptions(target?: "local" | "server") {
      const res = await callCoreApi("syncthing/get_options", { target: target || "local" })
      return {
        success: Boolean(res?.success),
        options: {
          maxSendKbps: Number(res?.options?.maxSendKbps || 0),
          maxRecvKbps: Number(res?.options?.maxRecvKbps || 0),
          localAnnounceEnabled: Boolean(res?.options?.localAnnounceEnabled ?? true),
          globalAnnounceEnabled: Boolean(res?.options?.globalAnnounceEnabled ?? true),
          relaysEnabled: Boolean(res?.options?.relaysEnabled ?? true),
          natEnabled: Boolean(res?.options?.natEnabled ?? true),
        },
      }
    },

    async updateSyncthingOptions(payload: {
      target: "local" | "server"
      max_send_kbps?: number
      max_recv_kbps?: number
      local_announce_enabled?: boolean
      global_announce_enabled?: boolean
      relays_enabled?: boolean
      nat_enabled?: boolean
    }) {
      return await callCoreApi("syncthing/update_options", payload)
    },

    async getSyncthingFolderIgnores(folderId: string, target?: "local" | "server") {
      const res = await callCoreApi("syncthing/get_ignores", {
        folder_id: folderId,
        target: target || "local",
      })
      return { success: Boolean(res?.success), lines: Array.isArray(res?.lines) ? res.lines : [] }
    },

    async setSyncthingFolderIgnores(folderId: string, lines: string[], target?: "local" | "server") {
      return await callCoreApi("syncthing/set_ignores", {
        folder_id: folderId,
        lines,
        target: target || "local",
      })
    },

    async overrideSyncthingFolder(folderId: string, target?: "local" | "server") {
      return await callCoreApi("syncthing/override_folder", {
        folder_id: folderId,
        target: target || "local",
      })
    },

    async revertSyncthingFolder(folderId: string, target?: "local" | "server") {
      return await callCoreApi("syncthing/revert_folder", {
        folder_id: folderId,
        target: target || "local",
      })
    },

    async setDevicePaused(deviceId: string, paused: boolean, target?: "local" | "server" | "both") {
      return await callCoreApi("set_device_paused", {
        device_id: deviceId,
        paused,
        target: target || "local",
      })
    },

    async resolvePendingDevice(deviceId: string, action: "accept" | "reject", target?: "local" | "server", name?: string) {
      try {
        const api = await getPyApi()
        if (api && api.resolve_pending_device) {
          const res = await api.resolve_pending_device({ device_id: deviceId, action, target: target || "local", name: name || "" })
          return res || { success: true }
        }
      } catch (err) {
        console.error("[RealApi] resolvePendingDevice error:", err)
        throw new Error(extractErrorMessage(err, "Gagal memproses permintaan koneksi."))
      }
      return { success: true }
    },

    async toggleLocalSyncthingDaemon(action?: "start" | "stop" | "toggle") {
      try {
        const api = await getPyApi()
        if (api && api.toggle_local_syncthing_daemon) {
          const res = await api.toggle_local_syncthing_daemon({ action: action || "toggle" })
          return res || { success: true, running: true }
        }
      } catch (err) {
        console.error("[RealApi] toggleLocalSyncthingDaemon error:", err)
        throw new Error(extractErrorMessage(err, "Gagal mengontrol daemon Syncthing."))
      }
      return { success: true, running: true }
    },

    async openSyncthingWebGui(target?: "local" | "server") {
      try {
        const api = await getPyApi()
        if (api && api.open_syncthing_web_gui) {
          const res = await api.open_syncthing_web_gui({ target: target || "server" })
          return res || { success: true, url: "" }
        }
      } catch (err) {
        console.error("[RealApi] openSyncthingWebGui error:", err)
        throw new Error(extractErrorMessage(err, "Gagal membuka Web GUI Syncthing."))
      }
      return { success: true, url: "" }
    },

    async executeBackupDialog(targetFile?: string) {
      try {
        const api = await getPyApi()
        if (api && api.execute_backup_dialog) {
          const res = await api.execute_backup_dialog({ target_file: targetFile || "" })
          return res || { success: false, error: "Core service did not return a response." }
        }
      } catch (err) {
        console.error("[RealApi] executeBackupDialog error:", err)
        throw new Error(extractErrorMessage(err, "Failed to create backup archive."))
      }
      return { success: false, error: "Backup service unavailable." }
    },

    async executeRestoreDialog(targetFile?: string, skipConfirm?: boolean) {
      try {
        const api = await getPyApi()
        if (api && api.execute_restore_dialog) {
          const res = await api.execute_restore_dialog({
            target_file: targetFile || "",
            skip_confirm: Boolean(skipConfirm),
          })
          return res || { success: false, error: "Core service did not return a response." }
        }
      } catch (err) {
        console.error("[RealApi] executeRestoreDialog error:", err)
        throw new Error(extractErrorMessage(err, "Failed to restore backup archive."))
      }
      return { success: false, error: "Restore service unavailable." }
    },

    async installUpdateFromZip(filePath?: string): Promise<{ success: boolean; cancelled?: boolean; restarting?: boolean; error?: string }> {
      try {
        const api = await getPyApi()
        if (api && api.install_update_from_zip) {
          const res = await api.install_update_from_zip({ filePath: filePath || "" })
          if (res) return res
        }
      } catch (err) {
        console.error("[RealApi] installUpdateFromZip error:", err)
        throw new Error(extractErrorMessage(err, "Gagal memasang pembaruan dari ZIP."))
      }
      return { success: false, error: "Layanan Core Service tidak merespons." }
    },

    async downloadAndInstallUpdate(downloadUrl?: string): Promise<{ success: boolean; installerLaunched?: boolean; message?: string; error?: string }> {
      try {
        const api = await getPyApi()
        if (api && api.download_and_install_update) {
          const res = await api.download_and_install_update({ downloadUrl: downloadUrl || "" })
          if (res) return res
        }
      } catch (err) {
        console.error("[RealApi] downloadAndInstallUpdate error:", err)
        const errMsg = extractErrorMessage(err, "Gagal mengunduh dan memasang pembaruan.")
        throw new Error(errMsg)
      }
      return { success: false, error: "Metode pembaruan otomatis tidak tersedia." }
    },

    async startUpdateDownload(downloadUrl?: string, version?: string) {
      const api = await getPyApi()
      if (api && api.start_update_download) {
        const res = await api.start_update_download({
          downloadUrl: downloadUrl || "",
          version: version || "",
        })
        if (res) return res
      }
      return { success: false, state: "error" as const, error: "Layanan pengunduh latar belakang tidak tersedia." }
    },

    async getUpdateDownloadStatus() {
      const api = await getPyApi()
      if (api && api.update_download_status) {
        const res = await api.update_download_status({})
        if (res) return res
      }
      return { success: false, state: "idle" as const }
    },

    async cancelUpdateDownload() {
      const api = await getPyApi()
      if (api && api.cancel_update_download) {
        const res = await api.cancel_update_download({})
        if (res) return res
      }
      return { success: false, state: "cancelled" as const }
    },

    async joinZeroTier(): Promise<void> {

      try {

        const api = await getPyApi()

        if (api && api.join_zerotier) await api.join_zerotier()

      } catch (err) {

        console.error("[RealApi] Join ZeroTier error:", err)

      }

    },


    async getEasyTierStatus() {
      try {
        const api = await getPyApi()
        if (api) {
          if (typeof api['easytier/status'] === 'function') {
            return await api['easytier/status']({})
          }
          if (typeof api.easytier_status === 'function') {
            return await api.easytier_status({})
          }
        }
      } catch (err) {
        console.warn('[RealApi] getEasyTierStatus error:', err)
      }
      return { running: false, error: 'Unavailable' }
    },

    async startEasyTier(payload: any) {
      try {
        const api = await getPyApi()
        if (api) {
          if (typeof api['easytier/start'] === 'function') {
            return await api['easytier/start'](payload || {})
          }
          if (typeof api.easytier_start === 'function') {
            return await api.easytier_start(payload || {})
          }
        }
      } catch (err) {
        console.error('[RealApi] startEasyTier error:', err)
        throw err
      }
      return { success: false, message: 'Core API unavailable' }
    },

    async stopEasyTier() {
      try {
        const api = await getPyApi()
        if (api) {
          if (typeof api['easytier/stop'] === 'function') {
            return await api['easytier/stop']({})
          }
          if (typeof api.easytier_stop === 'function') {
            return await api.easytier_stop({})
          }
        }
      } catch (err) {
        console.error('[RealApi] stopEasyTier error:', err)
        throw err
      }
      return { success: false, message: 'Core API unavailable' }
    },

    async getRemoteStatus() {
      try {
        const api = await getPyApi()
        if (api) {
          if (typeof api['remote/status'] === 'function') {
            return await api['remote/status']({})
          }
          if (typeof api.remote_status === 'function') {
            return await api.remote_status({})
          }
        }
      } catch (err) {
        console.warn('[RealApi] getRemoteStatus error:', err)
      }
      return { activeEngine: 'none', easytier: { running: false }, zerotier: { running: false } }
    },

    async setRemoteMode(mode: string) {
      try {
        const api = await getPyApi()
        if (api) {
          if (typeof api.set_remote_mode === 'function') {
            return await api.set_remote_mode({ mode })
          }
        }
      } catch (err) {
        console.error('[RealApi] setRemoteMode error:', err)
        throw err
      }
      return { success: false, message: 'Core API unavailable' }
    },

    async detectLocalSyncthing() {
      try {
        const res = await this.getSyncthingApiKeys()
        const localPort = String(res?.local?.port || "8384").trim() || "8384"
        const localApiKey = String(res?.local?.api_key || "").trim()
        const serverApiKey = String(res?.server?.api_key || "").trim()
        return {
          detected: Boolean(localApiKey),
          localPort,
          localApiKey,
          serverApiKey,
        }
      } catch {
        return {
          detected: false,
          localPort: "8384",
          localApiKey: "",
          serverApiKey: "",
        }
      }
    },

    async verifyZimaLogin(payload: {
      url?: string
      remoteId?: string
      wanUrl?: string
      username: string
      password: string
    }) {
      try {
        const res = await callCoreApi("wizard/verify_zimaos", payload)
        if (res && typeof res === "object") {
          return res
        }
      } catch (err) {
        return {
          success: false,
          message: extractErrorMessage(err, "Gagal memverifikasi akun ZimaOS"),
        }
      }
      return { success: false, message: "Core API unavailable" }
    },

    async commitWizardServer(payload: WizardCommitServerPayload) {
      try {
        const res = await callCoreApi("wizard/commit_server", { ...payload })
        if (res && typeof res === "object") {
          return res
        }
      } catch (err) {
        return {
          success: false,
          message: extractErrorMessage(err, "Gagal menyimpan konfigurasi server"),
        }
      }
      return { success: false, message: "Core API unavailable" }
    },

    async completeWizard() {
      try {
        const res = await callCoreApi("wizard/complete", {})
        if (res && typeof res === "object") {
          if (res.success) {
            currentSettings = { ...currentSettings, firstRunSetup: false }
          }
          return res
        }
      } catch (err) {
        return {
          success: false,
          message: extractErrorMessage(err, "Gagal menyelesaikan setup wizard"),
        }
      }
      return { success: false, message: "Core API unavailable" }
    },

    async resolveSharePath(path: string): Promise<ShareResolveResult> {
      try {
        const res = await callCoreApi("shares/resolve", { path })
        if (res && typeof res === "object") {
          return res as ShareResolveResult
        }
      } catch (err) {
        return {
          ok: false,
          code: "UNKNOWN_ERROR",
          message: extractErrorMessage(err, "Unable to resolve path."),
        }
      }
      return { ok: false, code: "UNKNOWN_ERROR", message: "Core API unavailable" }
    },

    async listShares(opts?: { serverId?: string; targetPath?: string }): Promise<ShareListResponse> {
      try {
        const res = await callCoreApi("shares/list", {
          server_id: opts?.serverId,
          target_path: opts?.targetPath,
        })
        if (res && typeof res === "object") {
          return {
            success: Boolean(res.success),
            shares: Array.isArray(res.shares) ? res.shares : [],
            public_base_url: typeof res.public_base_url === "string" ? res.public_base_url : "",
            is_admin: Boolean(res.is_admin),
            username: typeof res.username === "string" ? res.username : undefined,
            backend_url: typeof res.backend_url === "string" ? res.backend_url : undefined,
            error: typeof res.error === "string" ? res.error : undefined,
          }
        }
      } catch (err) {
        return {
          success: false,
          shares: [],
          public_base_url: "",
          is_admin: false,
          error: extractErrorMessage(err, "Failed to load active share links."),
        }
      }
      return {
        success: false,
        shares: [],
        public_base_url: "",
        is_admin: false,
        error: "Core API unavailable",
      }
    },

    async createShare(payload: ShareCreatePayload): Promise<ShareCreateResult> {
      try {
        // Never forward public_base_url from client — Backend enforces admin-only config (SECH-03)
        const cleanPayload: Record<string, unknown> = {
          path: payload.path,
          server_id: payload.server_id,
          password: payload.password ?? null,
          expires_in_hours: payload.expires_in_hours ?? null,
          role: payload.role ?? "viewer",
          max_upload_mb: payload.max_upload_mb ?? null,
          label: payload.label ?? null,
          copy_to_clipboard: payload.copy_to_clipboard ?? true,
        }
        const res = await callCoreApi("shares/create", cleanPayload)
        if (res && typeof res === "object") {
          return res as ShareCreateResult
        }
      } catch (err) {
        return {
          success: false,
          code: "UNKNOWN_ERROR",
          error: extractErrorMessage(err, "Failed to create share link."),
        }
      }
      return { success: false, code: "UNKNOWN_ERROR", error: "Core API unavailable" }
    },

    async quickSharePath(path: string): Promise<QuickShareResult> {
      try {
        const res = await callCoreApi("shares/quick", { path })
        if (res && typeof res === "object") {
          return res as QuickShareResult
        }
      } catch (err) {
        return {
          success: false,
          ok: false,
          code: "UNKNOWN_ERROR",
          error: extractErrorMessage(err, "Failed to create quick share link."),
        }
      }
      return {
        success: false,
        ok: false,
        code: "UNKNOWN_ERROR",
        error: "Core API unavailable",
      }
    },

    async sendToMobile(path: string): Promise<{ success: boolean; error?: string; ui_action?: string }> {
      try {
        const res = await callCoreApi("mobile_share/send", { path })
        if (res && typeof res === "object") {
          const obj = res as Record<string, unknown>
          if (obj.ui_action === "open_transfer_window") {
            try {
              const invoke = getTauriInvoke()
              if (invoke) {
                await invoke("open_transfer_window", { state: obj })
              }
            } catch {
              // ignore if already open or invoked outside Tauri
            }
          }
          return {
            success: Boolean(obj.success),
            error: typeof obj.error === "string" ? obj.error : undefined,
            ui_action: typeof obj.ui_action === "string" ? obj.ui_action : undefined,
          }
        }
      } catch (err) {
        return { success: false, error: extractErrorMessage(err, "Failed to send to device.") }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async listDeviceTargets(serverId?: string) {
      try {
        const res = await callCoreApi("shares/device_targets", serverId ? { server_id: serverId } : {})
        if (res && typeof res === "object") {
          const obj = res as Record<string, unknown>
          return {
            success: Boolean(obj.success),
            offline: Boolean(obj.offline),
            self_device_id: typeof obj.self_device_id === "string" ? obj.self_device_id : undefined,
            targets: Array.isArray(obj.targets) ? (obj.targets as ShareDeviceTarget[]) : [],
            own_devices: Array.isArray(obj.own_devices) ? (obj.own_devices as ShareDeviceTarget[]) : [],
            other_accounts: Array.isArray(obj.other_accounts)
              ? (obj.other_accounts as Array<{ username: string; devices: ShareDeviceTarget[] }>)
              : [],
            error: typeof obj.error === "string" ? obj.error : undefined,
          }
        }
      } catch (err) {
        return {
          success: false,
          offline: true,
          targets: [],
          own_devices: [],
          other_accounts: [],
          error: extractErrorMessage(err, "Failed to load devices."),
        }
      }
      return {
        success: false,
        offline: true,
        targets: [],
        own_devices: [],
        other_accounts: [],
        error: "Core API unavailable",
      }
    },

    async sendToDevice(payload) {
      try {
        const res = await callCoreApi("shares/send_to_device", payload as unknown as Record<string, unknown>)
        if (res && typeof res === "object") {
          const obj = res as Record<string, unknown>
          if (obj.ui_action === "open_transfer_window") {
            try {
              const invoke = getTauriInvoke()
              if (invoke) {
                await invoke("open_transfer_window", { state: obj })
              }
            } catch {
              // ignore if already open or invoked outside Tauri
            }
          }
          return {
            success: Boolean(obj.success),
            mode: typeof obj.mode === "string" ? obj.mode : undefined,
            pending_approval: Boolean(obj.pending_approval),
            delivered: typeof obj.delivered === "number" ? obj.delivered : undefined,
            target_device_name: typeof obj.target_device_name === "string" ? obj.target_device_name : undefined,
            ui_action: typeof obj.ui_action === "string" ? obj.ui_action : undefined,
            error: typeof obj.error === "string" ? obj.error : undefined,
          }
        }
      } catch (err) {
        return { success: false, error: extractErrorMessage(err, "Failed to send to device.") }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async copyPathViaMyServer(path: string): Promise<{ success: boolean; error?: string }> {
      try {
        const res = await callCoreApi("transfer/copy", { source: "context_menu", paths: [path] })
        if (res && typeof res === "object") {
          const obj = res as Record<string, unknown>
          return {
            success: Boolean(obj.success),
            error: typeof obj.error === "string" ? obj.error : undefined,
          }
        }
      } catch (err) {
        return { success: false, error: extractErrorMessage(err, "Failed to copy via MyServer.") }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async revokeShare(token: string, serverId?: string): Promise<ShareRevokeResult> {
      try {
        const res = await callCoreApi("shares/revoke", { token, server_id: serverId })
        if (res && typeof res === "object") {
          return res as ShareRevokeResult
        }
      } catch (err) {
        return {
          success: false,
          error: extractErrorMessage(err, "Failed to revoke share link."),
        }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async updateShareSettings(publicBaseUrl: string, serverId?: string): Promise<ShareSettingsResult> {
      try {
        const res = await callCoreApi("shares/settings", {
          public_base_url: publicBaseUrl,
          server_id: serverId,
        })
        if (res && typeof res === "object") {
          return res as ShareSettingsResult
        }
      } catch (err) {
        return {
          success: false,
          error: extractErrorMessage(err, "Failed to update Public Base URL."),
        }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async copyShareClipboard(text: string): Promise<boolean> {
      if (!text) return false
      try {
        const res = await callCoreApi("shares/copy_clipboard", { text })
        if (res && res.success === true) {
          return true
        }
      } catch {
        // Fall back to WebView clipboard API
      }
      try {
        if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
          await navigator.clipboard.writeText(text)
          return true
        }
      } catch {
        // Clipboard unavailable
      }
      return false
    },

    async setExplorerContextMenuEnabled(enabled: boolean): Promise<ExplorerContextMenuResult> {
      const res = await callCoreApi("settings/explorer_context_menu", { enabled })
      if (!res || typeof res !== "object" || res.success === false) {
        throw new Error(extractErrorMessage(res, "Failed to update Windows Explorer menu"))
      }
      const nextEnabled = res.enabled !== undefined ? Boolean(res.enabled) : Boolean(enabled)
      currentSettings = { ...currentSettings, explorerContextMenuEnabled: nextEnabled }
      return { success: true, enabled: nextEnabled }
    },

    async openShareWindow(target: ShareTargetInfo): Promise<void> {
      const invoke = getTauriInvoke()
      if (!invoke) return
      await invoke("open_share_window", { target })
    },

    async closeShareWindow(): Promise<void> {
      const invoke = getTauriInvoke()
      if (!invoke) return
      try {
        await invoke("close_share_window")
      } catch (err) {
        console.warn("[RealApi] closeShareWindow error:", extractErrorMessage(err, "Failed to close share window"))
      }
    },

    async getShareWindowTarget(): Promise<ShareTargetInfo | null> {
      const invoke = getTauriInvoke()
      if (!invoke) return null
      try {
        const res = await invoke("get_share_window_target")
        if (res && typeof res === "object") {
          return res as ShareTargetInfo
        }
        return null
      } catch (err) {
        console.warn("[RealApi] getShareWindowTarget error:", extractErrorMessage(err, "Failed to read share target"))
        return null
      }
    },

    async listShareAccountCandidates(serverId?: string): Promise<ShareAccountCandidatesResponse> {
      try {
        const res = await callCoreApi("shares/accounts/candidates", { server_id: serverId })
        if (res && typeof res === "object") {
          return {
            success: Boolean(res.success),
            accounts: Array.isArray(res.accounts) ? res.accounts : [],
            error: typeof res.error === "string" ? res.error : undefined,
          }
        }
      } catch (err) {
        return {
          success: false,
          accounts: [],
          error: extractErrorMessage(err, "Failed to load share account candidates."),
        }
      }
      return { success: false, accounts: [], error: "Core API unavailable" }
    },

    async listAccountShares(targetPath: string, serverId?: string): Promise<AccountShareListResponse> {
      try {
        const res = await callCoreApi("shares/accounts/list", {
          target_path: targetPath,
          server_id: serverId,
        })
        if (res && typeof res === "object") {
          return {
            success: Boolean(res.success),
            shares: Array.isArray(res.shares) ? res.shares : [],
            caller_role: typeof res.caller_role === "string" ? res.caller_role : undefined,
            error: typeof res.error === "string" ? res.error : undefined,
          }
        }
      } catch (err) {
        return {
          success: false,
          shares: [],
          error: extractErrorMessage(err, "Failed to load shared accounts."),
        }
      }
      return { success: false, shares: [], error: "Core API unavailable" }
    },

    async grantAccountShare(payload: {
      targetPath: string
      granteeUsername: string
      role: InternalShareRole
      serverId?: string
    }): Promise<AccountShareMutateResult> {
      try {
        const res = await callCoreApi("shares/accounts/grant", {
          target_path: payload.targetPath,
          grantee_username: payload.granteeUsername,
          role: payload.role,
          server_id: payload.serverId,
        })
        if (res && typeof res === "object") {
          return res as AccountShareMutateResult
        }
      } catch (err) {
        return {
          success: false,
          error: extractErrorMessage(err, "Failed to grant account access."),
        }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async updateAccountShareRole(
      grantId: number,
      role: InternalShareRole,
      serverId?: string
    ): Promise<AccountShareMutateResult> {
      try {
        const res = await callCoreApi("shares/accounts/update", {
          grant_id: grantId,
          role,
          server_id: serverId,
        })
        if (res && typeof res === "object") {
          return res as AccountShareMutateResult
        }
      } catch (err) {
        return {
          success: false,
          error: extractErrorMessage(err, "Failed to update account permission."),
        }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async revokeAccountShare(grantId: number, serverId?: string): Promise<AccountShareMutateResult> {
      try {
        const res = await callCoreApi("shares/accounts/revoke", {
          grant_id: grantId,
          server_id: serverId,
        })
        if (res && typeof res === "object") {
          return res as AccountShareMutateResult
        }
      } catch (err) {
        return {
          success: false,
          error: extractErrorMessage(err, "Failed to remove account access."),
        }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async getExplorerClipboard(): Promise<ExplorerClipboardState> {
      try {
        const res = await callCoreApi("transfer/clipboard/get", {})
        if (res && typeof res === "object") {
          return {
            kind: res.kind === "local" || res.kind === "server" ? res.kind : "empty",
            items: Array.isArray(res.items) ? res.items : [],
            server_id: typeof res.server_id === "string" ? res.server_id : undefined,
            server_name: typeof res.server_name === "string" ? res.server_name : undefined,
            copied_at: typeof res.copied_at === "number" ? res.copied_at : undefined,
            source_origin: typeof res.source_origin === "string" ? res.source_origin : undefined,
          }
        }
      } catch (err) {
        console.warn("[RealApi] getExplorerClipboard error:", extractErrorMessage(err, "Failed to read clipboard"))
      }
      return { kind: "empty", items: [] }
    },

    async copyServerItemsToClipboard(payload: {
      serverId?: string
      items: ExplorerClipboardItem[]
    }): Promise<{ success: boolean; clipboard?: ExplorerClipboardState; error?: string }> {
      try {
        const res = await callCoreApi("transfer/copy", {
          source: "companion",
          server_id: payload.serverId,
          items: payload.items.map((item) => ({
            relative_path: item.relative_path,
            name: item.name,
            is_dir: Boolean(item.is_dir),
            size: item.size,
          })),
        })
        if (res && typeof res === "object") {
          return res as { success: boolean; clipboard?: ExplorerClipboardState; error?: string }
        }
      } catch (err) {
        return {
          success: false,
          error: extractErrorMessage(err, "Failed to copy server items to clipboard."),
        }
      }
      return { success: false, error: "Core API unavailable" }
    },

    async clearExplorerClipboard(): Promise<{ success: boolean }> {
      try {
        const res = await callCoreApi("transfer/clipboard/clear", {})
        if (res && typeof res === "object") {
          return { success: Boolean(res.success !== false) }
        }
      } catch (err) {
        console.warn("[RealApi] clearExplorerClipboard error:", extractErrorMessage(err, "Failed to clear clipboard"))
      }
      return { success: false }
    },

    async browseTransferDirectory(opts?: {
      serverId?: string
      server_id?: string
      path?: string
      source?: "disks" | "shared"
    }): Promise<QuickPickerBrowseResponse> {
      try {
        const res = await callCoreApi("transfer/browse", {
          server_id: opts?.serverId ?? opts?.server_id,
          path: opts?.path ?? "",
          source: opts?.source ?? "disks",
        })
        if (res && typeof res === "object") {
          return {
            success: Boolean(res.success),
            server_id: typeof res.server_id === "string" ? res.server_id : undefined,
            server_name: typeof res.server_name === "string" ? res.server_name : undefined,
            current_path: typeof res.current_path === "string" ? res.current_path : "",
            parent_path: typeof res.parent_path === "string" ? res.parent_path : "",
            effective_role: typeof res.effective_role === "string" ? res.effective_role : "viewer",
            writable: Boolean(res.writable),
            view_mode: res.view_mode,
            items: Array.isArray(res.items) ? res.items : [],
            needsAuth: Boolean(res.needsAuth),
            error: typeof res.error === "string" ? res.error : undefined,
          }
        }
      } catch (err) {
        return {
          success: false,
          current_path: opts?.path ?? "",
          parent_path: "",
          effective_role: "viewer",
          writable: false,
          items: [],
          error: extractErrorMessage(err, "Failed to browse server directory."),
        }
      }
      return {
        success: false,
        current_path: opts?.path ?? "",
        parent_path: "",
        effective_role: "viewer",
        writable: false,
        items: [],
        error: "Core API unavailable",
      }
    },

    async startTransferPaste(payload: TransferPastePayload): Promise<TransferStatusResponse> {
      const serverId = payload.serverId ?? payload.server_id ?? ""
      const destRel = payload.destRel ?? payload.dest_rel ?? ""
      try {
        const res = await callCoreApi("transfer/paste", {
          source: "quick_picker",
          server_id: serverId,
          dest_rel: destRel,
        })
        if (res && typeof res === "object") {
          const obj = res as Record<string, unknown>
          return {
            ...(obj as TransferStatusResponse),
            status: typeof obj.status === "string" ? (obj.status as TransferStatusResponse["status"]) : "scanning",
            total_files: typeof obj.total_files === "number" ? obj.total_files : 0,
            completed_files: typeof obj.completed_files === "number" ? obj.completed_files : 0,
            bytes_done: typeof obj.bytes_done === "number" ? obj.bytes_done : 0,
            bytes_total: typeof obj.bytes_total === "number" ? obj.bytes_total : 0,
            speed_bps: typeof obj.speed_bps === "number" ? obj.speed_bps : 0,
            active_workers: typeof obj.active_workers === "number" ? obj.active_workers : 0,
            max_workers: typeof obj.max_workers === "number" ? obj.max_workers : 3,
            items: Array.isArray(obj.items) ? obj.items : [],
          }
        }
      } catch (err) {
        return {
          success: false,
          status: "error",
          total_files: 0,
          completed_files: 0,
          bytes_done: 0,
          bytes_total: 0,
          speed_bps: 0,
          active_workers: 0,
          max_workers: 3,
          items: [],
          error: extractErrorMessage(err, "Failed to start paste transfer."),
        }
      }
      return {
        success: false,
        status: "error",
        total_files: 0,
        completed_files: 0,
        bytes_done: 0,
        bytes_total: 0,
        speed_bps: 0,
        active_workers: 0,
        max_workers: 3,
        items: [],
        error: "Core API unavailable",
      }
    },

    async getTransferStatus(): Promise<TransferStatusResponse> {
      try {
        const res = await callCoreApi("transfer/status", {})
        if (res && typeof res === "object") {
          const obj = res as Record<string, unknown>
          const rawStatus = typeof obj.status === "string" ? obj.status : "idle"
          return {
            ...(obj as TransferStatusResponse),
            status: (rawStatus === "failed" ? "error" : rawStatus) as TransferStatusResponse["status"],
            items: Array.isArray(obj.items) ? obj.items : [],
          }
        }
      } catch (err) {
        return {
          success: false,
          status: "error",
          total_files: 0,
          completed_files: 0,
          bytes_done: 0,
          bytes_total: 0,
          speed_bps: 0,
          active_workers: 0,
          max_workers: 3,
          items: [],
          error: extractErrorMessage(err, "Failed to load transfer status."),
        }
      }
      return {
        success: false,
        status: "idle",
        total_files: 0,
        completed_files: 0,
        bytes_done: 0,
        bytes_total: 0,
        speed_bps: 0,
        active_workers: 0,
        max_workers: 3,
        items: [],
      }
    },

    async resolveTransferConflict(payload: {
      jobId: string
      action: TransferConflictAction
      applyToAll?: boolean
    }): Promise<TransferStatusResponse> {
      try {
        const res = await callCoreApi("transfer/resolve_conflict", {
          job_id: payload.jobId,
          action: payload.action,
          apply_to_all: payload.applyToAll,
        })
        if (res && typeof res === "object") {
          return res as TransferStatusResponse
        }
      } catch (err) {
        return {
          success: false,
          status: "error",
          total_files: 0,
          completed_files: 0,
          bytes_done: 0,
          bytes_total: 0,
          speed_bps: 0,
          active_workers: 0,
          max_workers: 3,
          items: [],
          error: extractErrorMessage(err, "Failed to resolve transfer conflict."),
        }
      }
      return {
        success: false,
        status: "error",
        total_files: 0,
        completed_files: 0,
        bytes_done: 0,
        bytes_total: 0,
        speed_bps: 0,
        active_workers: 0,
        max_workers: 3,
        items: [],
        error: "Core API unavailable",
      }
    },

    async pauseTransferJob(jobId?: string): Promise<TransferStatusResponse> {
      try {
        const res = await callCoreApi("transfer/pause", { job_id: jobId })
        if (res && typeof res === "object") {
          return res as TransferStatusResponse
        }
      } catch (err) {
        return {
          success: false,
          status: "error",
          total_files: 0,
          completed_files: 0,
          bytes_done: 0,
          bytes_total: 0,
          speed_bps: 0,
          active_workers: 0,
          max_workers: 3,
          items: [],
          error: extractErrorMessage(err, "Failed to pause transfer."),
        }
      }
      return {
        success: false,
        status: "error",
        total_files: 0,
        completed_files: 0,
        bytes_done: 0,
        bytes_total: 0,
        speed_bps: 0,
        active_workers: 0,
        max_workers: 3,
        items: [],
        error: "Core API unavailable",
      }
    },

    async resumeTransferJob(jobId?: string): Promise<TransferStatusResponse> {
      try {
        const res = await callCoreApi("transfer/resume", { job_id: jobId })
        if (res && typeof res === "object") {
          return res as TransferStatusResponse
        }
      } catch (err) {
        return {
          success: false,
          status: "error",
          total_files: 0,
          completed_files: 0,
          bytes_done: 0,
          bytes_total: 0,
          speed_bps: 0,
          active_workers: 0,
          max_workers: 3,
          items: [],
          error: extractErrorMessage(err, "Failed to resume transfer."),
        }
      }
      return {
        success: false,
        status: "error",
        total_files: 0,
        completed_files: 0,
        bytes_done: 0,
        bytes_total: 0,
        speed_bps: 0,
        active_workers: 0,
        max_workers: 3,
        items: [],
        error: "Core API unavailable",
      }
    },

    async cancelTransferJob(jobId?: string): Promise<TransferStatusResponse> {
      try {
        const res = await callCoreApi("transfer/cancel", { job_id: jobId })
        if (res && typeof res === "object") {
          return res as TransferStatusResponse
        }
      } catch (err) {
        return {
          success: false,
          status: "error",
          total_files: 0,
          completed_files: 0,
          bytes_done: 0,
          bytes_total: 0,
          speed_bps: 0,
          active_workers: 0,
          max_workers: 3,
          items: [],
          error: extractErrorMessage(err, "Failed to cancel transfer."),
        }
      }
      return {
        success: false,
        status: "error",
        total_files: 0,
        completed_files: 0,
        bytes_done: 0,
        bytes_total: 0,
        speed_bps: 0,
        active_workers: 0,
        max_workers: 3,
        items: [],
        error: "Core API unavailable",
      }
    },

    async clearTransferHistory(): Promise<{ success: boolean }> {
      try {
        const res = await callCoreApi("transfer/clear", {})
        if (res && typeof res === "object") {
          return { success: Boolean(res.success !== false) }
        }
      } catch (err) {
        console.warn("[RealApi] clearTransferHistory error:", extractErrorMessage(err, "Failed to clear transfer history"))
      }
      return { success: false }
    },

    async setExplorerHotkeyEnabled(enabled: boolean): Promise<{ success: boolean; enabled: boolean; error?: string }> {
      const res = await callCoreApi("settings/explorer_hotkey", { enabled })
      if (!res || typeof res !== "object" || res.success === false) {
        throw new Error(extractErrorMessage(res, "Failed to update Explorer hotkey setting"))
      }
      const nextEnabled = res.enabled !== undefined ? Boolean(res.enabled) : Boolean(enabled)
      const invoke = getTauriInvoke()
      if (invoke) {
        try {
          await invoke("set_explorer_hotkey_enabled", { enabled: nextEnabled })
        } catch (err) {
          console.warn("[RealApi] set_explorer_hotkey_enabled invoke error:", extractErrorMessage(err, "Failed to sync Rust hotkey"))
        }
      }
      currentSettings = { ...currentSettings, explorerHotkeyEnabled: nextEnabled }
      return { success: true, enabled: nextEnabled }
    },

    async openTransferWindow(initialState?: { mode?: TransferWindowMode; [key: string]: unknown }): Promise<void> {
      const invoke = getTauriInvoke()
      if (!invoke) return
      await invoke("open_transfer_window", { state: initialState ?? { mode: "progress" } })
    },

    async closeTransferWindow(): Promise<void> {
      const invoke = getTauriInvoke()
      if (!invoke) return
      try {
        await invoke("close_transfer_window")
      } catch (err) {
        console.warn("[RealApi] closeTransferWindow error:", extractErrorMessage(err, "Failed to close transfer window"))
      }
    },

    async getTransferWindowState(): Promise<Record<string, unknown> | null> {
      const invoke = getTauriInvoke()
      if (!invoke) return null
      try {
        const res = await invoke("get_transfer_window_state")
        if (res && typeof res === "object") {
          return res as Record<string, unknown>
        }
        return null
      } catch (err) {
        console.warn("[RealApi] getTransferWindowState error:", extractErrorMessage(err, "Failed to read transfer window state"))
        return null
      }
    },

    async showWindow(): Promise<void> {
      const invoke = getTauriInvoke()
      if (!invoke) return
      try {
        await invoke("show_window")
      } catch (err) {
        console.warn("[RealApi] showWindow error:", extractErrorMessage(err, "Failed to show window"))
      }
    },

    async getPendingCrossOpenRequests(): Promise<IncomingCrossOpenRequest[]> {
      try {
        const res = await callCoreApi("cross_open/pending", {})
        if (res && Array.isArray(res.requests)) {
          return res.requests as IncomingCrossOpenRequest[]
        }
      } catch (err) {
        console.warn("[RealApi] getPendingCrossOpenRequests error:", extractErrorMessage(err, "Failed to load pending requests"))
      }
      return []
    },

    async respondCrossOpenRequest(
      requestId: string,
      decision: "approve" | "decline",
      alwaysAccept?: boolean
    ): Promise<{ success: boolean; status?: string; error?: string }> {
      try {
        const res = await callCoreApi("cross_open/respond", {
          request_id: requestId,
          decision,
          always_accept: Boolean(alwaysAccept),
        })
        if (res && typeof res === "object") {
          return {
            success: Boolean(res.success),
            status: typeof res.status === "string" ? res.status : undefined,
            error: typeof res.error === "string" ? res.error : undefined,
          }
        }
        return { success: false, error: "Unexpected response" }
      } catch (err) {
        return { success: false, error: extractErrorMessage(err, "Failed to respond to request") }
      }
    },

    async openShareReceiveFolder(): Promise<{ success: boolean; path?: string; error?: string }> {
      try {
        const res = await callCoreApi("share/open_receive_folder", {})
        return {
          success: Boolean(res?.success),
          path: typeof res?.path === "string" ? res.path : undefined,
          error: typeof res?.error === "string" ? res.error : undefined,
        }
      } catch (err) {
        return { success: false, error: extractErrorMessage(err, "Failed to open folder") }
      }
    },

    async browseShareReceiveFolder(title?: string): Promise<{ success: boolean; path?: string; error?: string }> {
      try {
        const res = await callCoreApi("share/browse_receive_folder", { title: title || "" })
        return {
          success: Boolean(res?.success),
          path: typeof res?.path === "string" ? res.path : undefined,
          error: typeof res?.error === "string" ? res.error : undefined,
        }
      } catch (err) {
        return { success: false, error: extractErrorMessage(err, "Failed to browse folder") }
      }
    },
  }

}

