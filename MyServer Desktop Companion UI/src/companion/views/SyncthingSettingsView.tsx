import { useCallback, useEffect, useId, useState } from "react"
import {
  Check,
  ExternalLink,
  Eye,
  EyeOff,
  FolderSync,
  Globe,
  Key,
  Laptop,
  Network,
  Power,
  RefreshCw,
  Server,
  ShieldAlert,
  Wifi,
} from "lucide-react"
import { FooterStatus, TrayChip } from "../FlyoutShell"
import { getCompanionApi } from "../api"
import { getTranslation } from "../i18n"
import { errorText, useCompanion, useNotice } from "../store"
import type { ServerDetails, SyncthingFullStatus } from "../types"
import {
  AccordionSection,
  Button,
  Card,
  Chip,
  Mono,
  Toggle,
  cx,
} from "../ui"
import { ViewBody, type ViewProps } from "./shared"

function extractHost(rawUrl: string): string {
  const s = (rawUrl || "").trim()
  if (!s) return ""
  try {
    const withProto = /^https?:\/\//i.test(s) ? s : `http://${s}`
    return new URL(withProto).hostname || s
  } catch {
    return s.replace(/^https?:\/\//i, "").split(/[/:]/)[0] || ""
  }
}

export default function SyncthingSettingsView({ go }: ViewProps) {
  const api = getCompanionApi()
  const { settings } = useCompanion()
  const { notify } = useNotice()
  const t = getTranslation(settings?.language)
  const isId = settings?.language === "id"

  const [fullStatus, setFullStatus] = useState<SyncthingFullStatus | null>(null)
  const [serverDetails, setServerDetails] = useState<ServerDetails | null>(null)
  const [loading, setLoading] = useState(true)

  // Local Daemon & API Key
  const [daemonBusy, setDaemonBusy] = useState(false)
  const [localPort, setLocalPort] = useState("8384")
  const [localAutoStart, setLocalAutoStart] = useState(true)
  const [localBinPath, setLocalBinPath] = useState("")
  const [localApiKey, setLocalApiKey] = useState("")
  const [savingLocal, setSavingLocal] = useState(false)

  // Server Route & API Key
  const [serverRouteMode, setServerRouteMode] = useState<"auto" | "lan" | "wan">("auto")
  const [serverLanMode, setServerLanMode] = useState<"inherit" | "custom">("inherit")
  const [serverLanIp, setServerLanIp] = useState("")
  const [serverLanPort, setServerLanPort] = useState("8384")
  const [serverLanHttps, setServerLanHttps] = useState(false)
  const [serverWanUrl, setServerWanUrl] = useState("")
  const [serverWanPort, setServerWanPort] = useState("8384")
  const [serverWanHttps, setServerWanHttps] = useState(false)
  const [serverApiKey, setServerApiKey] = useState("")
  const [savingServer, setSavingServer] = useState(false)
  const [savingKeys, setSavingKeys] = useState(false)
  const [showKeys, setShowKeys] = useState(false)

  // Connection test
  const [testStatus, setTestStatus] = useState<"idle" | "testing" | "online" | "offline">("idle")
  const [testMessage, setTestMessage] = useState("")

  // Bulk auto-accept disable
  const [bulkDisableBusy, setBulkDisableBusy] = useState(false)

  // Global Bandwidth & Discovery Options
  const [optTarget, setOptTarget] = useState<"local" | "server">("local")
  const [optMaxSend, setOptMaxSend] = useState("0")
  const [optMaxRecv, setOptMaxRecv] = useState("0")
  const [optLocalDisc, setOptLocalDisc] = useState(true)
  const [optGlobalDisc, setOptGlobalDisc] = useState(true)
  const [optRelays, setOptRelays] = useState(true)
  const [optNat, setOptNat] = useState(true)
  const [savingOpts, setSavingOpts] = useState(false)
  const optSendId = useId()
  const optRecvId = useId()

  const autoStartId = useId()
  const localPortId = useId()
  const localKeyId = useId()
  const serverKeyId = useId()
  const lanIpId = useId()
  const lanPortId = useId()
  const wanUrlId = useId()
  const wanPortId = useId()

  const loadAll = useCallback(async () => {
    try {
      const [st, cfg, keys, srv] = await Promise.all([
        api.getSyncthingFullStatus().catch(() => null),
        api.getSyncthingConfig?.().catch(() => null) ?? Promise.resolve(null),
        api.getSyncthingApiKeys?.().catch(() => null) ?? Promise.resolve(null),
        api.getServerDetails().catch(() => null),
      ])
      if (st) setFullStatus(st)
      if (srv) setServerDetails(srv)
      if (cfg) {
        if (cfg.local) {
          setLocalPort(String(cfg.local.port || "8384"))
          setLocalAutoStart(Boolean(cfg.local.auto_start ?? true))
          setLocalBinPath(String(cfg.local.binary_path || ""))
          if (cfg.local.api_key) setLocalApiKey(String(cfg.local.api_key))
        }
        if (cfg.server) {
          const rm = String(cfg.server.route_mode || "auto").toLowerCase()
          setServerRouteMode(rm === "lan" || rm === "wan" ? rm : "auto")
          setServerLanMode(cfg.server.lan_mode === "custom" ? "custom" : "inherit")
          setServerLanIp(String(cfg.server.lan_ip || ""))
          setServerLanPort(String(cfg.server.lan_port || "8384"))
          setServerLanHttps(Boolean(cfg.server.lan_https))
          setServerWanUrl(String(cfg.server.wan_url || ""))
          setServerWanPort(String(cfg.server.wan_port || "8384"))
          setServerWanHttps(Boolean(cfg.server.wan_https))
          if (cfg.server.api_key) setServerApiKey(String(cfg.server.api_key))
        }
      }
      if (keys) {
        const rawKeys = keys as typeof keys & { local_api_key?: string; server_api_key?: string }
        const localKey = rawKeys?.local?.api_key ?? rawKeys?.local_api_key
        const serverKey = rawKeys?.server?.api_key ?? rawKeys?.server_api_key
        if (localKey) setLocalApiKey(String(localKey))
        if (serverKey) setServerApiKey(String(serverKey))
      }
    } finally {
      setLoading(false)
    }
  }, [api])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  useEffect(() => {
    void api.getSyncthingOptions?.(optTarget)
      .then((res) => {
        if (res?.success && res.options) {
          setOptMaxSend(String(res.options.maxSendKbps ?? 0))
          setOptMaxRecv(String(res.options.maxRecvKbps ?? 0))
          setOptLocalDisc(Boolean(res.options.localAnnounceEnabled ?? true))
          setOptGlobalDisc(Boolean(res.options.globalAnnounceEnabled ?? true))
          setOptRelays(Boolean(res.options.relaysEnabled ?? true))
          setOptNat(Boolean(res.options.natEnabled ?? true))
        }
      })
      .catch(() => undefined)
  }, [api, optTarget])

  const handleSaveGlobalOptions = async () => {
    setSavingOpts(true)
    try {
      const res = await api.updateSyncthingOptions?.({
        target: optTarget,
        max_send_kbps: Math.max(0, Number(optMaxSend) || 0),
        max_recv_kbps: Math.max(0, Number(optMaxRecv) || 0),
        local_announce_enabled: optLocalDisc,
        global_announce_enabled: optGlobalDisc,
        relays_enabled: optRelays,
        nat_enabled: optNat,
      })
      if (res?.success) {
        notify(isId ? "Pengaturan bandwidth dan jaringan tersimpan." : "Bandwidth and discovery options saved.", "success")
      } else {
        notify(res?.error || (isId ? "Gagal menyimpan pengaturan." : "Failed to save options."), "danger")
      }
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setSavingOpts(false)
    }
  }

  const daemonRunning = Boolean(fullStatus?.daemon?.running)
  const locOnline = Boolean(fullStatus?.local?.online)
  const srvOnline = Boolean(fullStatus?.server?.online)

  const autoAcceptEnabledCount =
    (fullStatus?.local?.devices || []).filter((d) => !d.is_self && d.autoAcceptFolders).length +
    (fullStatus?.server?.devices || []).filter((d) => !d.is_self && d.autoAcceptFolders).length

  const handleToggleDaemon = async () => {
    setDaemonBusy(true)
    try {
      const res = await api.toggleLocalSyncthingDaemon("toggle")
      notify(
        res.running
          ? (isId ? "Daemon Syncthing lokal dijalankan." : "Local Syncthing daemon started.")
          : (isId ? "Daemon Syncthing lokal dihentikan." : "Local Syncthing daemon stopped."),
        res.running ? "success" : "neutral",
      )
      await loadAll()
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setDaemonBusy(false)
    }
  }

  const handleSaveLocalConfig = async () => {
    setSavingLocal(true)
    try {
      await api.saveSyncthingLocalConfig({
        port: localPort.trim() || "8384",
        auto_start: localAutoStart,
        binary_path: localBinPath.trim(),
        api_key: localApiKey.trim(),
      })
      notify(isId ? "Konfigurasi lokal tersimpan." : "Local configuration saved.", "success")
      await loadAll()
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setSavingLocal(false)
    }
  }

  const handleSaveServerRoute = async () => {
    setSavingServer(true)
    try {
      await api.saveSyncthingServerRoute({
        route_mode: serverRouteMode,
        lan_mode: serverLanMode,
        lan_ip: serverLanIp.trim(),
        lan_port: serverLanPort.trim() || "8384",
        lan_https: serverLanHttps,
        wan_url: serverWanUrl.trim(),
        wan_port: serverWanPort.trim() || "8384",
        wan_https: serverWanHttps,
        api_key: serverApiKey.trim(),
      })
      notify(isId ? "Rute Syncthing server tersimpan." : "Server Syncthing route saved.", "success")
      await loadAll()
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setSavingServer(false)
    }
  }

  const handleSaveApiKeys = async () => {
    setSavingKeys(true)
    try {
      await api.saveSyncthingApiKeys({
        local_api_key: localApiKey.trim(),
        local_port: localPort.trim() || "8384",
        server_api_key: serverApiKey.trim(),
        server_port: serverLanPort.trim() || "8384",
      })
      notify(isId ? "Kunci REST API tersimpan." : "REST API keys saved.", "success")
      await loadAll()
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setSavingKeys(false)
    }
  }

  const handleTestServerConnection = async () => {
    setTestStatus("testing")
    setTestMessage(isId ? "Menguji koneksi..." : "Testing connection...")
    try {
      const inheritedHost = extractHost(serverDetails?.activeHost || "")
      const effectiveLanHost = serverLanMode === "custom" ? extractHost(serverLanIp) : inheritedHost
      let targetHost = ""
      let targetPort = "8384"
      let useHttps = false
      if (serverRouteMode === "wan" || (serverRouteMode === "auto" && !effectiveLanHost && serverWanUrl.trim())) {
        targetHost = extractHost(serverWanUrl)
        targetPort = serverWanPort.trim() || "8384"
        useHttps = serverWanHttps
      } else {
        targetHost = effectiveLanHost || "127.0.0.1"
        targetPort = serverLanPort.trim() || "8384"
        useHttps = serverLanHttps
      }
      if (!targetHost) {
        setTestStatus("offline")
        setTestMessage(isId ? "Host target belum diisi." : "Target host is empty.")
        return
      }
      const url = `${useHttps ? "https" : "http"}://${targetHost}:${targetPort}`
      const res = await api.testSyncthingTarget(url, useHttps)
      if (res?.online) {
        setTestStatus("online")
        setTestMessage(res.message || `Online (${res.latency_ms ?? 0} ms)`)
      } else {
        setTestStatus("offline")
        setTestMessage(res?.message || (isId ? "Koneksi gagal." : "Connection failed."))
      }
    } catch (err) {
      setTestStatus("offline")
      setTestMessage(errorText(err, settings?.language))
    }
  }

  const handleDisableAllAutoAccept = async () => {
    setBulkDisableBusy(true)
    try {
      const res = await api.disableAllSyncthingAutoAccept?.("both")
      if (res && res.success) {
        const count = res.updated ?? 0
        notify(
          isId
            ? `Auto-accept dinonaktifkan pada ${count} perangkat.`
            : `Disabled auto-accept on ${count} device(s).`,
          "success",
        )
        await loadAll()
      } else {
        notify(res?.error || (isId ? "Gagal memperbarui kebijakan perangkat." : "Failed to update device policy."), "danger")
      }
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    } finally {
      setBulkDisableBusy(false)
    }
  }

  const handleOpenGui = async (target: "local" | "server") => {
    try {
      await api.openSyncthingWebGui(target)
    } catch (err) {
      notify(errorText(err, settings?.language), "danger")
    }
  }

  return (
    <>
      <ViewBody className="space-y-3 pb-6">
        {loading ? (
          <Card className="p-4 text-center text-micro text-ink-subtle">
            {isId ? "Memuat pengaturan Syncthing..." : "Loading Syncthing settings..."}
          </Card>
        ) : (
          <>
            {/* 1. Local Daemon Control */}
            <AccordionSection
              title={isId ? "Daemon Syncthing Lokal" : "Local Syncthing Daemon"}
              subtitle={isId ? "Kontrol proses lokal dan port HTTP" : "Local process control and HTTP port"}
              icon={Laptop}
              defaultOpen={true}
              badge={
                <Chip tone={daemonRunning ? "success" : "neutral"} size="sm">
                  {daemonRunning ? (isId ? "Aktif" : "Running") : (isId ? "Berhenti" : "Stopped")}
                </Chip>
              }
            >
              <div className="flex flex-col gap-2.5">
                <div className="flex items-center justify-between gap-2 rounded-tile border border-line bg-surface p-2.5">
                  <div className="min-w-0 flex-1">
                    <p className="text-micro font-semibold text-ink">
                      {isId ? "Status layanan lokal" : "Local service status"}
                    </p>
                    <p className="truncate font-mono text-nano text-ink-subtle">
                      127.0.0.1:{localPort} · {locOnline ? "API Online" : "API Offline"}
                    </p>
                  </div>
                  <Button
                    size="sm"
                    variant={daemonRunning ? "soft" : "primary"}
                    icon={Power}
                    state={daemonBusy ? "busy" : "idle"}
                    onClick={() => void handleToggleDaemon()}
                  >
                    {daemonRunning ? (isId ? "Hentikan" : "Stop") : (isId ? "Jalankan" : "Start")}
                  </Button>
                </div>

                <div className="flex items-center justify-between gap-2 rounded-tile border border-line bg-surface px-3 py-2">
                  <label htmlFor={autoStartId} className="min-w-0 flex-1 cursor-pointer">
                    <span className="block text-micro font-semibold text-ink">
                      {isId ? "Jalankan otomatis saat aplikasi mulai" : "Start automatically on app launch"}
                    </span>
                    <span className="block text-nano text-ink-subtle">
                      {isId ? "Menyalakan daemon Syncthing lokal secara otomatis" : "Starts the local Syncthing daemon on startup"}
                    </span>
                  </label>
                  <Toggle
                    id={autoStartId}
                    label={isId ? "Jalankan otomatis" : "Auto-start daemon"}
                    checked={localAutoStart}
                    onChange={(next) => setLocalAutoStart(next)}
                  />
                </div>

                <div className="flex items-end gap-2">
                  <div className="flex-1">
                    <label htmlFor={localPortId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                      {isId ? "Port Web UI / REST API Lokal" : "Local Web UI / REST API Port"}
                    </label>
                    <input
                      id={localPortId}
                      type="text"
                      value={localPort}
                      onChange={(e) => setLocalPort(e.target.value)}
                      placeholder="8384"
                      className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                    />
                  </div>
                  <Button
                    size="sm"
                    variant="secondary"
                    state={savingLocal ? "busy" : "idle"}
                    onClick={() => void handleSaveLocalConfig()}
                  >
                    {isId ? "Simpan" : "Save"}
                  </Button>
                </div>
              </div>
            </AccordionSection>

            {/* 2. Folder Auto-Accept Policy */}
            <AccordionSection
              title={isId ? "Kebijakan Auto-Accept Folder" : "Folder Auto-Accept Policy"}
              subtitle={isId ? "Kendalikan penerimaan folder otomatis dari perangkat lain" : "Control automatic folder acceptance from remote devices"}
              icon={ShieldAlert}
              defaultOpen={true}
              badge={
                autoAcceptEnabledCount > 0 ? (
                  <Chip tone="warning" size="sm">
                    {autoAcceptEnabledCount} {isId ? "Aktif" : "Active"}
                  </Chip>
                ) : (
                  <Chip tone="success" size="sm">
                    {isId ? "Manual" : "Manual"}
                  </Chip>
                )
              }
            >
              <div className="flex flex-col gap-2.5 rounded-tile border border-line bg-surface p-3">
                <p className="text-micro leading-relaxed text-ink-subtle">
                  {isId
                    ? "Perangkat baru yang dipasangkan secara default menggunakan persetujuan folder manual (autoAcceptFolders: mati) agar jalur folder selalu Anda pilih sendiri."
                    : "Newly paired devices default to manual folder approval (autoAcceptFolders: off) so you always choose the destination path."}
                </p>
                <div className="flex items-center justify-between gap-2 border-t border-line pt-2.5">
                  <span className="text-nano text-ink-muted">
                    {autoAcceptEnabledCount > 0
                      ? (isId
                        ? `${autoAcceptEnabledCount} perangkat lama masih mengaktifkan auto-accept.`
                        : `${autoAcceptEnabledCount} existing device(s) still have auto-accept enabled.`)
                      : (isId
                        ? "Semua perangkat saat ini menggunakan persetujuan manual."
                        : "All devices currently require manual folder approval.")}
                  </span>
                  <Button
                    size="sm"
                    variant={autoAcceptEnabledCount > 0 ? "primary" : "secondary"}
                    state={bulkDisableBusy ? "busy" : "idle"}
                    data-testid="bulk-disable-auto-accept"
                    onClick={() => void handleDisableAllAutoAccept()}
                    className="shrink-0"
                  >
                    {isId ? "Matikan Semua" : "Disable All"}
                  </Button>
                </div>
              </div>
            </AccordionSection>

            {/* 3. Server Connection & Dual-Route */}
            <AccordionSection
              title={isId ? "Koneksi & Rute Server" : "Server Connection & Routes"}
              subtitle={isId ? "Pengaturan jalur LAN dan WAN Syncthing server" : "LAN and WAN route settings for Server Syncthing"}
              icon={Network}
              badge={
                <Chip tone={srvOnline ? "success" : "neutral"} size="sm">
                  {srvOnline ? "Online" : "Offline"}
                </Chip>
              }
            >
              <div className="flex flex-col gap-2.5">
                <div className="grid grid-cols-3 gap-1.5" role="group" aria-label="Route mode">
                  {(["auto", "lan", "wan"] as const).map((mode) => (
                    <button
                      key={mode}
                      type="button"
                      onClick={() => setServerRouteMode(mode)}
                      className={cx(
                        "cursor-pointer rounded-control border px-2 py-1.5 text-micro font-medium transition",
                        serverRouteMode === mode
                          ? "border-transparent bg-brand font-semibold text-brand-ink"
                          : "border-line bg-surface-sunken text-ink-subtle hover:text-ink",
                      )}
                    >
                      {mode === "auto" ? "Auto" : mode.toUpperCase()}
                    </button>
                  ))}
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label htmlFor={lanIpId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                      {isId ? "Host / IP LAN (Opsional)" : "LAN Host / IP (Optional)"}
                    </label>
                    <input
                      id={lanIpId}
                      type="text"
                      value={serverLanIp}
                      onChange={(e) => {
                        setServerLanIp(e.target.value)
                        setServerLanMode(e.target.value.trim() ? "custom" : "inherit")
                      }}
                      placeholder={extractHost(serverDetails?.activeHost || "") || "nas.local"}
                      className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                    />
                  </div>
                  <div>
                    <label htmlFor={lanPortId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                      {isId ? "Port LAN" : "LAN Port"}
                    </label>
                    <input
                      id={lanPortId}
                      type="text"
                      value={serverLanPort}
                      onChange={(e) => setServerLanPort(e.target.value)}
                      placeholder="8384"
                      className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label htmlFor={wanUrlId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                      {isId ? "Host / URL WAN" : "WAN Host / URL"}
                    </label>
                    <input
                      id={wanUrlId}
                      type="text"
                      value={serverWanUrl}
                      onChange={(e) => setServerWanUrl(e.target.value)}
                      placeholder="sync.example.com"
                      className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                    />
                  </div>
                  <div>
                    <label htmlFor={wanPortId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                      {isId ? "Port WAN" : "WAN Port"}
                    </label>
                    <input
                      id={wanPortId}
                      type="text"
                      value={serverWanPort}
                      onChange={(e) => setServerWanPort(e.target.value)}
                      placeholder="8384"
                      className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                    />
                  </div>
                </div>

                {testStatus !== "idle" && (
                  <div
                    className={cx(
                      "rounded-control border px-2.5 py-1.5 text-nano font-medium",
                      testStatus === "online"
                        ? "border-success-line bg-success-soft text-success-ink"
                        : testStatus === "offline"
                          ? "border-danger-line bg-danger-soft text-danger-ink"
                          : "border-line bg-surface-sunken text-ink-subtle",
                    )}
                  >
                    {testMessage}
                  </div>
                )}

                <div className="grid grid-cols-2 gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={Wifi}
                    state={testStatus === "testing" ? "busy" : "idle"}
                    onClick={() => void handleTestServerConnection()}
                  >
                    {isId ? "Uji Koneksi" : "Test Connection"}
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    icon={Check}
                    state={savingServer ? "busy" : "idle"}
                    onClick={() => void handleSaveServerRoute()}
                  >
                    {isId ? "Simpan Rute" : "Save Route"}
                  </Button>
                </div>
              </div>
            </AccordionSection>

            {/* 4. REST API Keys */}
            <AccordionSection
              title={isId ? "Kunci REST API" : "REST API Keys"}
              subtitle={isId ? "Autentikasi API Syncthing lokal dan server" : "Local and server Syncthing API authentication"}
              icon={Key}
            >
              <div className="flex flex-col gap-2.5">
                <div>
                  <label htmlFor={localKeyId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                    {isId ? "API Key Lokal" : "Local API Key"}
                  </label>
                  <input
                    id={localKeyId}
                    type={showKeys ? "text" : "password"}
                    value={localApiKey}
                    onChange={(e) => setLocalApiKey(e.target.value)}
                    placeholder={isId ? "Deteksi otomatis dari config.xml lokal" : "Auto-detected from local config.xml"}
                    className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                  />
                </div>
                <div>
                  <label htmlFor={serverKeyId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                    {isId ? "API Key Server" : "Server API Key"}
                  </label>
                  <input
                    id={serverKeyId}
                    type={showKeys ? "text" : "password"}
                    value={serverApiKey}
                    onChange={(e) => setServerApiKey(e.target.value)}
                    placeholder={isId ? "Tempel API Key dari Syncthing Server" : "Paste API Key from Server Syncthing"}
                    className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                  />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <Button
                    size="sm"
                    variant="soft"
                    icon={showKeys ? EyeOff : Eye}
                    onClick={() => setShowKeys((v) => !v)}
                  >
                    {showKeys ? (isId ? "Sembunyikan" : "Hide") : (isId ? "Tampilkan" : "Reveal")}
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    state={savingKeys ? "busy" : "idle"}
                    onClick={() => void handleSaveApiKeys()}
                  >
                    {isId ? "Simpan API Key" : "Save API Keys"}
                  </Button>
                </div>
              </div>
            </AccordionSection>

            {/* 4b. Bandwidth & Discovery Options */}
            <AccordionSection
              title={isId ? "Bandwidth & Penemuan Jaringan" : "Bandwidth & Discovery"}
              subtitle={isId ? "Batas kecepatan global, Relay, dan NAT" : "Global rate limits, Relay, and NAT"}
              icon={Wifi}
            >
              <div className="flex flex-col gap-2.5">
                <div className="grid grid-cols-2 gap-1.5" role="tablist">
                  {(["local", "server"] as const).map((k) => (
                    <button
                      key={k}
                      type="button"
                      role="tab"
                      aria-selected={optTarget === k}
                      onClick={() => setOptTarget(k)}
                      className={cx(
                        "cursor-pointer rounded-control border px-2 py-1 text-micro font-medium transition",
                        optTarget === k
                          ? "border-transparent bg-brand font-semibold text-brand-ink"
                          : "border-line bg-surface-sunken text-ink-subtle hover:text-ink",
                      )}
                    >
                      {k === "local" ? (isId ? "Node Lokal" : "Local Node") : (isId ? "Node Server" : "Server Node")}
                    </button>
                  ))}
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label htmlFor={optRecvId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                      {isId ? "Batas Unduh (KB/s)" : "Max Download (KB/s)"}
                    </label>
                    <input
                      id={optRecvId}
                      type="number"
                      min={0}
                      value={optMaxRecv}
                      onChange={(e) => setOptMaxRecv(e.target.value)}
                      placeholder="0 = unlimited"
                      className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                    />
                  </div>
                  <div>
                    <label htmlFor={optSendId} className="mb-1 block text-nano font-semibold text-ink-subtle">
                      {isId ? "Batas Unggah (KB/s)" : "Max Upload (KB/s)"}
                    </label>
                    <input
                      id={optSendId}
                      type="number"
                      min={0}
                      value={optMaxSend}
                      onChange={(e) => setOptMaxSend(e.target.value)}
                      placeholder="0 = unlimited"
                      className="w-full rounded-control border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-micro text-ink focus-visible:outline-2 focus-visible:outline-brand"
                    />
                  </div>
                </div>

                <div className="flex flex-col gap-2 rounded-tile border border-line bg-surface p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-micro font-medium text-ink">
                      {isId ? "Local Discovery (LAN)" : "Local Discovery (LAN)"}
                    </span>
                    <Toggle label="Local Discovery" checked={optLocalDisc} onChange={setOptLocalDisc} />
                  </div>
                  <div className="h-px bg-line" />
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-micro font-medium text-ink">
                      {isId ? "Global Discovery" : "Global Discovery"}
                    </span>
                    <Toggle label="Global Discovery" checked={optGlobalDisc} onChange={setOptGlobalDisc} />
                  </div>
                  <div className="h-px bg-line" />
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-micro font-medium text-ink">
                      {isId ? "Relaying" : "Relaying"}
                    </span>
                    <Toggle label="Relaying" checked={optRelays} onChange={setOptRelays} />
                  </div>
                  <div className="h-px bg-line" />
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-micro font-medium text-ink">
                      {isId ? "NAT Traversal (UPnP)" : "NAT Traversal (UPnP)"}
                    </span>
                    <Toggle label="NAT Traversal" checked={optNat} onChange={setOptNat} />
                  </div>
                </div>

                <Button
                  size="sm"
                  variant="primary"
                  state={savingOpts ? "busy" : "idle"}
                  onClick={() => void handleSaveGlobalOptions()}
                >
                  {isId ? "Simpan Pengaturan Jaringan" : "Save Network Options"}
                </Button>
              </div>
            </AccordionSection>

            {/* 5. Web GUI Shortcuts */}
            <Card className="flex flex-col gap-2 p-3">
              <span className="text-micro font-semibold text-ink">
                {isId ? "Buka Web GUI Syncthing" : "Open Syncthing Web GUI"}
              </span>
              <div className="grid grid-cols-2 gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  icon={ExternalLink}
                  onClick={() => void handleOpenGui("local")}
                >
                  {isId ? "GUI Lokal" : "Local GUI"}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  icon={Globe}
                  onClick={() => void handleOpenGui("server")}
                >
                  {isId ? "GUI Server" : "Server GUI"}
                </Button>
              </div>
            </Card>
          </>
        )}
      </ViewBody>

      <FooterStatus
        showNoticePill={false}
        title={isId ? "Pengaturan Teknis" : "Technical Settings"}
        chips={
          <>
            <TrayChip
              icon={RefreshCw}
              title={isId ? "Muat ulang status" : "Refresh status"}
              onClick={() => void loadAll()}
            >
              {isId ? "Muat Ulang" : "Refresh"}
            </TrayChip>
            <TrayChip
              icon={FolderSync}
              title={isId ? "Kembali ke Syncthing" : "Back to Syncthing"}
              onClick={() => go("backup")}
            >
              {isId ? "Folder & Sync" : "Folders & Sync"}
            </TrayChip>
          </>
        }
      />
    </>
  )
}
