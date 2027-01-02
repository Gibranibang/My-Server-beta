import { useCallback, useEffect, useState } from "react"
import { Copy, ExternalLink, Monitor, ShieldCheck, Smartphone, Square, Play, UserX } from "lucide-react"
import { useCompanion, useNotice } from "../store"
import { Button, cx } from "../ui"
import type { ViewProps } from "./shared"

interface ScreenMonitorInfo {
  id: string
  name: string
  width: number
  height: number
  dpi_scale: number
  is_primary: boolean
}

interface PendingConfirmInfo {
  session_id: string
  client_device_id: string
  client_name: string
  mode: "view_only" | "control"
}

interface StreamStats {
  route_tier: "lan" | "p2p" | "relay" | "unknown"
  capture_ms?: number
  encode_ms?: number
  fps: number
  net_rtt_ms: number
  packet_loss_pct: number
  bitrate_kbps: number
  active_codec: string
  active_gpu: string
}

interface ScreenHostStatus {
  running: boolean
  pid?: number | null
  device_id: string
  host_pubkey_b64: string
  signaling_connected: boolean
  session_state: string
  active_session_id?: string | null
  active_peer_name?: string | null
  permission_mode?: "view_only" | "control" | null
  monitors: ScreenMonitorInfo[]
  active_monitor_id: string
  pending_confirm?: PendingConfirmInfo | null
  latest_stats?: StreamStats | null
  secure_desktop_warning?: string | null
  uipi_warning?: string | null
  last_error?: string | null
  always_on?: boolean
  recent_logs?: string[]
}

interface TrustedPeer {
  id: number
  client_device_id: string
  client_name: string
  host_device_id: string
}

function invokeTauri<T = unknown>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  const w = window as unknown as {
    __TAURI_INTERNALS__?: { invoke?: (c: string, a?: Record<string, unknown>) => Promise<T> }
    __TAURI__?: { core?: { invoke?: (c: string, a?: Record<string, unknown>) => Promise<T> } }
  }
  if (w.__TAURI_INTERNALS__?.invoke) {
    return w.__TAURI_INTERNALS__.invoke(cmd, args)
  }
  if (w.__TAURI__?.core?.invoke) {
    return w.__TAURI__.core.invoke(cmd, args)
  }
  return Promise.reject(new Error("Tauri runtime not available"))
}

function formatMmSs(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  const m = Math.floor(s / 60)
  const r = s % 60
  return `${m < 10 ? "0" : ""}${m}:${r < 10 ? "0" : ""}${r}`
}

export default function ScreenStreamView(_props: ViewProps) {
  const { settings } = useCompanion()
  const { notify } = useNotice()
  const isId = settings?.language === "id"
  const [subTab, setSubTab] = useState<"host" | "viewer">("host")
  const [status, setStatus] = useState<ScreenHostStatus | null>(null)
  const [peers, setPeers] = useState<TrustedPeer[]>([])
  const [busy, setBusy] = useState(false)
  const [pinKind, setPinKind] = useState<"guest" | "pair">("guest")
  const [pinMode, setPinMode] = useState<"view_only" | "control">("view_only")
  const [pinValue, setPinValue] = useState("")
  const [pinExpiresAt, setPinExpiresAt] = useState(0)
  const [nowMs, setNowMs] = useState(() => Date.now())
  const [armedKey, setArmedKey] = useState("")

  const refresh = useCallback(async () => {
    try {
      const st = await invokeTauri<ScreenHostStatus>("screen_host_status")
      setStatus(st)
    } catch {
      setStatus(null)
    }
    try {
      const res = await invokeTauri<{ trusted_peers?: TrustedPeer[]; peers?: TrustedPeer[] } | TrustedPeer[]>("screen_host_list_trusted_peers")
      if (Array.isArray(res)) setPeers(res)
      else if (Array.isArray(res?.trusted_peers)) setPeers(res.trusted_peers)
      else if (Array.isArray(res?.peers)) setPeers(res.peers)
    } catch {
      // Backend might be offline or user not signed in.
    }
  }, [])

  useEffect(() => {
    void refresh()
    const onHostEvent = () => {
      void refresh()
    }
    window.addEventListener("myserver:screen-host-event", onHostEvent)
    return () => window.removeEventListener("myserver:screen-host-event", onHostEvent)
  }, [refresh])

  useEffect(() => {
    if (!pinExpiresAt) return
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [pinExpiresAt])

  useEffect(() => {
    if (!armedKey) return
    const timer = window.setTimeout(() => setArmedKey(""), 2400)
    return () => window.clearTimeout(timer)
  }, [armedKey])

  const handleToggleHost = async () => {
    if (busy) return
    setBusy(true)
    try {
      if (status?.running) {
        const next = await invokeTauri<ScreenHostStatus>("screen_host_stop")
        setStatus(next)
        notify(isId ? "Host sidecar dihentikan." : "Host sidecar stopped.", "neutral")
      } else {
        const next = await invokeTauri<ScreenHostStatus>("screen_host_start", { options: {} })
        setStatus(next)
        notify(isId ? "Host sidecar aktif." : "Host sidecar started.", "success")
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err || "Action failed"), "danger")
    } finally {
      setBusy(false)
    }
  }

  const handleToggleAlwaysOn = async (checked: boolean) => {
    setBusy(true)
    try {
      const next = await invokeTauri<ScreenHostStatus>("screen_host_set_always_on", {
        enabled: checked,
        options: {},
      })
      setStatus(next)
      notify(
        checked
          ? isId
            ? "Always On aktif: host PC berjalan otomatis bersama My-Server."
            : "Always On enabled: PC host auto-starts with My-Server."
          : isId
            ? "Always On dimatikan."
            : "Always On disabled.",
        "success"
      )
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err || "Update failed"), "danger")
    } finally {
      setBusy(false)
    }
  }

  const handleGeneratePin = async () => {
    try {
      const res = await invokeTauri<{ pin?: string; pin_code?: string; ttl_sec?: number }>(
        "screen_host_generate_pin",
        { request: { kind: pinKind, mode: pinMode, ttl_sec: 180 } }
      )
      const code = res.pin || res.pin_code || ""
      setPinValue(code)
      setPinExpiresAt(Date.now() + (res.ttl_sec || 180) * 1000)
      setNowMs(Date.now())
    } catch (err) {
      notify(err instanceof Error ? err.message : "PIN generation failed", "danger")
    }
  }

  const handleDecision = async (accepted: boolean) => {
    const req = status?.pending_confirm
    if (!req) return
    try {
      await invokeTauri("screen_host_decide_session", {
        sessionId: req.session_id,
        accepted,
        grantedMode: req.mode,
        reason: accepted ? null : "host_declined",
      })
      void refresh()
    } catch (err) {
      notify(err instanceof Error ? err.message : "Decision failed", "danger")
    }
  }

  const handleKick = async () => {
    if (armedKey !== "kick") {
      setArmedKey("kick")
      return
    }
    setArmedKey("")
    try {
      await invokeTauri("screen_host_kick_session", {
        sessionId: status?.active_session_id || null,
        reason: "host_kicked",
      })
      void refresh()
    } catch (err) {
      notify(err instanceof Error ? err.message : "Kick failed", "danger")
    }
  }

  const handleRevoke = async (peerId: number) => {
    const key = `revoke:${peerId}`
    if (armedKey !== key) {
      setArmedKey(key)
      return
    }
    setArmedKey("")
    try {
      await invokeTauri("screen_host_revoke_trusted_peer", { peerId })
      setPeers((prev) => prev.filter((p) => p.id !== peerId))
      notify(isId ? "Perangkat tepercaya dicabut." : "Trusted device revoked.", "success")
    } catch (err) {
      notify(err instanceof Error ? err.message : "Revoke failed", "danger")
    }
  }

  const handleOpenViewer = async (targetKind: "pc_host" | "android_host") => {
    try {
      await invokeTauri("open_backend_window")
      const tab = targetKind === "android_host" ? "mirror_hp" : "remote_pc"
      window.setTimeout(() => {
        notify(
          isId
            ? `Pilih perangkat ${tab === "mirror_hp" ? "Remote Phone" : "Remote PC"} di tab Screen Stream.`
            : `Select a ${tab === "mirror_hp" ? "Remote Phone" : "Remote PC"} host in Screen Stream.`,
          "neutral"
        )
      }, 150)
    } catch (err) {
      notify(err instanceof Error ? err.message : "Failed to open Screen Stream hub", "danger")
    }
  }

  const pinRemaining = pinExpiresAt ? Math.max(0, Math.ceil((pinExpiresAt - nowMs) / 1000)) : 0

  return (
    <div className="flex flex-col gap-3 p-3.5 text-ink">
      {/* Sub-Menu Switcher */}
      <div className="grid grid-cols-2 gap-1 rounded-full bg-surface-sunken p-1">
        <button
          type="button"
          onClick={() => setSubTab("host")}
          className={cx(
            "flex min-h-[34px] items-center justify-center gap-1.5 rounded-full text-label font-semibold transition",
            subTab === "host" ? "bg-brand-soft text-brand-ink" : "text-ink-muted hover:text-ink"
          )}
        >
          <Monitor className="size-3.5" />
          <span>{isId ? "Remote PC" : "Remote PC"}</span>
        </button>
        <button
          type="button"
          onClick={() => setSubTab("viewer")}
          className={cx(
            "flex min-h-[34px] items-center justify-center gap-1.5 rounded-full text-label font-semibold transition",
            subTab === "viewer" ? "bg-brand-soft text-brand-ink" : "text-ink-muted hover:text-ink"
          )}
        >
          <Smartphone className="size-3.5" />
          <span>{isId ? "Remote Phone" : "Remote Phone"}</span>
        </button>
      </div>

      {subTab === "host" ? (
        <>
          {/* Host Confirm Prompt */}
          {status?.pending_confirm && (
            <div className="rounded-card border border-brand bg-surface p-3 shadow-card">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="text-label font-bold text-ink">
                    {isId ? "Permintaan Akses Masuk" : "Incoming Access Request"}
                  </p>
                  <p className="mt-0.5 truncate text-micro text-ink-muted">
                    {status.pending_confirm.client_name} ({status.pending_confirm.mode})
                  </p>
                </div>
              </div>
              <div className="mt-2.5 flex gap-2">
                <Button
                  size="sm"
                  variant="danger"
                  className="flex-1"
                  onClick={() => void handleDecision(false)}
                >
                  {isId ? "Tolak" : "Decline"}
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  className="flex-1"
                  onClick={() => void handleDecision(true)}
                >
                  {isId ? "Izinkan" : "Allow"}
                </Button>
              </div>
            </div>
          )}

          {/* Sidecar Status Card */}
          <div className="rounded-card bg-surface p-3 shadow-card">
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <p className="text-body font-bold text-ink">myserver-screen.exe</p>
                <p className="truncate text-micro text-ink-muted">
                  {status?.running
                    ? `PID ${status.pid ?? "-"} · ${status.session_state || "ready"}`
                    : isId ? "Sidecar tidak aktif" : "Sidecar stopped"}
                </p>
              </div>
              <span
                className={cx(
                  "shrink-0 rounded-full px-2.5 py-0.5 text-micro font-bold",
                  status?.running ? "bg-brand-soft text-brand-ink" : "bg-surface-sunken text-ink-muted"
                )}
              >
                {status?.running ? (isId ? "Aktif" : "Live") : "Idle"}
              </span>
            </div>

            {status?.secure_desktop_warning && (
              <p className="mt-2 rounded-control bg-warning-soft px-2.5 py-1.5 text-micro text-warning-ink">
                {status.secure_desktop_warning}
              </p>
            )}
            {status?.uipi_warning && (
              <p className="mt-2 rounded-control bg-warning-soft px-2.5 py-1.5 text-micro text-warning-ink">
                {status.uipi_warning}
              </p>
            )}

            {status?.last_error && (
              <p className="mt-2 rounded-control bg-danger-soft px-2.5 py-1.5 text-micro text-danger-ink">
                {status.last_error}
              </p>
            )}

            {status?.recent_logs && status.recent_logs.length > 0 && (
              <details className="mt-2 rounded-control bg-surface-sunken px-2.5 py-1.5">
                <summary className="cursor-pointer select-none text-micro font-medium text-ink-muted">
                  {isId ? `Log Sidecar (${status.recent_logs.length})` : `Sidecar Logs (${status.recent_logs.length})`}
                </summary>
                <pre className="mt-1.5 max-h-36 overflow-y-auto whitespace-pre-wrap break-all font-mono text-[10px] leading-relaxed text-ink-muted">
                  {status.recent_logs.slice(-40).join("\n")}
                </pre>
              </details>
            )}

            <label className="mt-2.5 flex cursor-pointer items-center justify-between gap-2 rounded-control bg-surface-sunken px-2.5 py-2">
              <div className="min-w-0">
                <p className="text-micro font-semibold text-ink">
                  {isId ? "Selalu Aktif (Host Latar)" : "Always On (Background Host)"}
                </p>
                <p className="text-[11px] leading-snug text-ink-muted">
                  {isId
                    ? "Auto-start diam-diam di tray bersama My-Server."
                    : "Auto-start silently in tray with My-Server."}
                </p>
              </div>
              <input
                type="checkbox"
                className="size-4 shrink-0 accent-[#4D7C0F]"
                checked={Boolean(status?.always_on)}
                disabled={busy}
                onChange={(ev) => void handleToggleAlwaysOn(ev.target.checked)}
              />
            </label>

            <div className="mt-2.5 flex gap-2">
              <Button
                size="sm"
                variant={status?.running ? "danger" : "primary"}
                icon={status?.running ? Square : Play}
                className="flex-1"
                disabled={busy}
                onClick={() => void handleToggleHost()}
              >
                {status?.running ? (isId ? "Stop Host" : "Stop Host") : (isId ? "Mulai Host" : "Start Host")}
              </Button>
              {status?.active_session_id && (
                <Button
                  size="sm"
                  variant="danger"
                  className={cx("flex-1", armedKey === "kick" && "!bg-[#DC2626] !text-white")}
                  onClick={() => void handleKick()}
                >
                  {armedKey === "kick" ? (isId ? "Yakin Putus?" : "Confirm Kick") : (isId ? "Putus" : "Kick")}
                </Button>
              )}
            </div>

            {status?.latest_stats && (
              <div className="mt-2.5 rounded-control bg-surface-sunken p-2 font-mono text-micro tabular-nums">
                <div className="grid grid-cols-3 gap-1.5 text-center">
                  <div>
                    <span className="block text-ink-muted">FPS</span>
                    <span className="font-bold text-ink">{Math.round(status.latest_stats.fps)}</span>
                  </div>
                  <div>
                    <span className="block text-ink-muted">RTT</span>
                    <span className="font-bold text-ink">{Math.round(status.latest_stats.net_rtt_ms)} ms</span>
                  </div>
                  <div>
                    <span className="block text-ink-muted">ROUTE</span>
                    <span className="font-bold text-ink uppercase">{status.latest_stats.route_tier}</span>
                  </div>
                </div>
                <div className="mt-1.5 flex items-center justify-between gap-2 border-t border-line pt-1.5 text-[10px] text-ink-muted">
                  <span className="truncate font-semibold text-ink">
                    {status.latest_stats.active_codec || "H.264"}
                  </span>
                  <span className="shrink-0">
                    Cap {typeof status.latest_stats.capture_ms === "number" ? status.latest_stats.capture_ms.toFixed(1) : "-"}ms · Enc{" "}
                    {typeof status.latest_stats.encode_ms === "number" ? status.latest_stats.encode_ms.toFixed(1) : "-"}ms
                  </span>
                </div>
              </div>
            )}
          </div>

          {/* PIN Generator */}
          <div className="rounded-card bg-surface p-3 shadow-card">
            <p className="text-label font-bold text-ink">
              {isId ? "Generator PIN Host" : "Host PIN Generator"}
            </p>
            <div className="mt-2 grid grid-cols-2 gap-2">
              <select
                value={pinKind}
                onChange={(e) => setPinKind(e.target.value === "pair" ? "pair" : "guest")}
                className="h-9 w-full appearance-none rounded-full bg-surface-sunken px-3 text-micro font-semibold text-ink outline-none"
                aria-label={isId ? "Jenis PIN" : "PIN Type"}
              >
                <option value="guest">{isId ? "Tamu Lintas Akun" : "Guest Cross-Account"}</option>
                <option value="pair">{isId ? "Pair Akun Sendiri" : "Same-Account Pair"}</option>
              </select>
              <select
                value={pinMode}
                onChange={(e) => setPinMode(e.target.value === "control" ? "control" : "view_only")}
                className="h-9 w-full appearance-none rounded-full bg-surface-sunken px-3 text-micro font-semibold text-ink outline-none"
                aria-label={isId ? "Izin Akses" : "Permission"}
              >
                <option value="view_only">{isId ? "Lihat Saja" : "View-Only"}</option>
                <option value="control">{isId ? "Kontrol Penuh" : "Allow Control"}</option>
              </select>
            </div>
            <div className="mt-2 flex gap-2">
              <Button size="sm" variant="secondary" className="flex-1" onClick={() => void handleGeneratePin()}>
                {isId ? "Buat PIN" : "Generate PIN"}
              </Button>
              {pinValue && (
                <Button
                  size="sm"
                  variant="primary"
                  icon={Copy}
                  className="flex-1"
                  onClick={() => {
                    void navigator.clipboard?.writeText(pinValue)
                    notify(isId ? "PIN disalin." : "PIN copied.", "success")
                  }}
                >
                  {isId ? "Salin" : "Copy"}
                </Button>
              )}
            </div>
            {pinValue && (
              <div className="mt-2.5 flex items-center justify-between rounded-control bg-brand-soft px-3 py-2 text-brand-ink">
                <span className="font-mono text-[19px] font-extrabold tracking-[0.16em] tabular-nums">
                  {pinValue}
                </span>
                <span className="rounded-full bg-black/10 px-2 py-0.5 font-mono text-micro font-bold tabular-nums">
                  {pinRemaining > 0 ? formatMmSs(pinRemaining) : (isId ? "HABIS" : "EXP")}
                </span>
              </div>
            )}
          </div>

          {/* Trusted Devices */}
          <div className="rounded-card bg-surface p-3 shadow-card">
            <div className="flex items-center justify-between">
              <p className="flex items-center gap-1.5 text-label font-bold text-ink">
                <ShieldCheck className="size-3.5 text-brand" />
                <span>{isId ? "Perangkat Tepercaya" : "Trusted Devices"}</span>
              </p>
              <span className="rounded-full bg-brand-soft px-2 py-0.5 font-mono text-micro font-bold tabular-nums text-brand-ink">
                {peers.length}
              </span>
            </div>
            {peers.length === 0 ? (
              <p className="mt-2 text-micro text-ink-muted">
                {isId ? "Belum ada perangkat tepercaya." : "No paired trusted devices yet."}
              </p>
            ) : (
              <div className="mt-2 divide-y divide-line">
                {peers.map((peer) => {
                  const key = `revoke:${peer.id}`
                  const armed = armedKey === key
                  return (
                    <div key={peer.id} className="flex items-center justify-between gap-2 py-2 first:pt-0 last:pb-0">
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-label font-semibold text-ink">{peer.client_name || peer.client_device_id}</p>
                        <p className="truncate text-micro text-ink-muted">{peer.client_device_id}</p>
                      </div>
                      <Button
                        size="sm"
                        variant="danger"
                        icon={UserX}
                        className={cx("shrink-0", armed && "!bg-[#DC2626] !text-white")}
                        onClick={() => void handleRevoke(peer.id)}
                      >
                        {armed ? (isId ? "Yakin?" : "Confirm") : (isId ? "Cabut" : "Revoke")}
                      </Button>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </>
      ) : (
        <div className="flex flex-col gap-2.5">
          <div className="rounded-card bg-surface p-3 shadow-card">
            <p className="text-body font-bold text-ink">
              {isId ? "Jendela Viewer Terpisah (WebView2)" : "Dedicated Viewer Window (WebView2)"}
            </p>
            <p className="mt-1 text-micro text-ink-muted">
              {isId
                ? "Buka jendela resizable terakselerasi hardware untuk melihat dan mengontrol layar HP Android atau PC lain."
                : "Open a hardware-accelerated resizable window to view and control an Android phone or another PC."}
            </p>
            <div className="mt-3 flex gap-2">
              <Button
                size="sm"
                variant="primary"
                icon={ExternalLink}
                className="flex-1"
                onClick={() => void handleOpenViewer("android_host")}
              >
                {isId ? "Remote Phone" : "Remote Phone"}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                icon={Monitor}
                className="flex-1"
                onClick={() => void handleOpenViewer("pc_host")}
              >
                {isId ? "Remote PC" : "Remote PC"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
