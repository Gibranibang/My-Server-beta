import React from "react"
import "@testing-library/jest-dom/vitest"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { createMockApi, setCompanionApi, type CompanionApi } from "../api"
import { createRealApi } from "../api.real"
import { CompanionStoreProvider, NoticeProvider, useNotice } from "../store"
import FilesView from "../views/FilesView"
import HomeView from "../views/HomeView"
import type { Drive, FileManagerSourcePayload, FileManagerSourceStatus } from "../types"

function NoticeSpy() {
  const { notice } = useNotice()
  return (
    <div data-testid="notice-spy">
      {notice ? `${notice.tone}:${notice.text}` : ""}
    </div>
  )
}

interface SetupOptions {
  language?: "en" | "id"
  fileManagerClickTarget?: "explorer" | "zimaos"
  initialDrives?: Drive[]
  initialSource?: FileManagerSourceStatus
  configureImpl?: (payload: FileManagerSourcePayload) => Promise<FileManagerSourceStatus>
}

function setupFilesView(opts: SetupOptions = {}) {
  const api: CompanionApi = createMockApi()
  const baseLoadSettings = api.loadSettings.bind(api)
  api.loadSettings = vi.fn(async () => ({
    ...(await baseLoadSettings()),
    firstRunSetup: false,
    language: opts.language ?? "id",
    fileManagerClickTarget: opts.fileManagerClickTarget ?? "explorer",
  }))

  api.subscribeMetrics = vi.fn(() => () => {}) as unknown as CompanionApi["subscribeMetrics"]
  api.subscribePower = vi.fn((cb) => {
    cb("online")
    return () => {}
  }) as unknown as CompanionApi["subscribePower"]
  api.getServerDetails = vi.fn(async () => ({
    serverId: "srv_1",
    serverName: "Server Utama",
    activeHost: "127.0.0.1",
    activeRoute: "lan",
    routes: [{ id: "lan", name: "LAN", url: "http://127.0.0.1:80", active: true }],
    activeProfile: "Admin",
    profiles: ["Admin"],
    uptimeStr: "1d",
  })) as unknown as CompanionApi["getServerDetails"]

  const baseListDrives = api.listDrives.bind(api)
  api.listDrives = vi.fn(async () =>
    opts.initialDrives !== undefined ? opts.initialDrives : await baseListDrives(),
  )
  api.openZimaFileManager = vi.fn(async () => {})
  api.openBackendFileManager = vi.fn(async () => ({ success: true, url: "http://127.0.0.1:8080/" }))
  api.openFileExplorer = vi.fn(async () => {})

  const initialSource: FileManagerSourceStatus = opts.initialSource ?? {
    success: true,
    source: "zimaos",
    hasCredentials: false,
    backendOnline: true,
    smbMode: "zimaos",
    needsAuth: false,
  }
  api.getFileManagerSource = vi.fn(async () => ({ ...initialSource }))

  const baseConfigure = api.configureFileManagerSource!.bind(api)
  api.configureFileManagerSource = vi.fn(async (payload: FileManagerSourcePayload) => {
    if (opts.configureImpl) {
      return await opts.configureImpl(payload)
    }
    return await baseConfigure(payload)
  })

  setCompanionApi(api)
  const rendered = render(
    <NoticeProvider>
      <CompanionStoreProvider>
        <NoticeSpy />
        <FilesView />
      </CompanionStoreProvider>
    </NoticeProvider>,
  )
  return { api, ...rendered }
}

describe("FilesView SMB source toggle & Backend login (D-06, SMB-05)", () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    localStorage.clear()
    delete (window as any).__TAURI_INTERNALS__
    setCompanionApi(createMockApi())
  })

  it("preserves 100% of existing FilesView elements (D-06 Zero Overhaul)", async () => {
    const { container } = setupFilesView({ language: "en" })

    expect(await screen.findByRole("button", { name: "Mount All Server Drives" })).toBeInTheDocument()
    expect(screen.getByText("ZimaOS Files")).toBeInTheDocument()
    expect(screen.getByText("PeerDrop")).toBeInTheDocument()
    expect(screen.getByText("Network Drive (SMB)")).toBeInTheDocument()
    expect(await screen.findByText("Drive Z:")).toBeInTheDocument()
    expect(screen.getByText("[DATA]")).toBeInTheDocument()
    expect(screen.getByText("Drive Y:")).toBeInTheDocument()
    expect(screen.getByText("[Toshiba 1TB]")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Disconnect All Drives" })).toBeInTheDocument()
    expect(screen.getByText("SMBv3 Active")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Open UNC" })).toBeInTheDocument()

    // StorageDotBar SVGs remain rendered inside DriveCards
    const dotBarSvgs = container.querySelectorAll('svg[viewBox="0 0 252 18"]')
    expect(dotBarSvgs.length).toBe(2)

    cleanup()

    setupFilesView({ language: "en", fileManagerClickTarget: "zimaos" })
    expect(await screen.findByText("File Explorer")).toBeInTheDocument()
  })

  it("toggles to Backend, submits login, clears password, refreshes drives, shows Chip/Mono/TextAction, and routes tile to openBackendFileManager", async () => {
    const { api } = setupFilesView({ language: "id" })

    const tablist = await screen.findByRole("tablist", { name: "Sumber Penyimpanan SMB" })
    expect(tablist).toBeInTheDocument()
    const zimaTab = screen.getByRole("tab", { name: "ZimaOS" })
    const backendTab = screen.getByRole("tab", { name: "Backend" })
    expect(zimaTab).toHaveAttribute("aria-selected", "true")
    expect(backendTab).toHaveAttribute("aria-selected", "false")

    fireEvent.click(backendTab)

    expect(backendTab).toHaveAttribute("aria-selected", "true")
    const userInput = await screen.findByLabelText("Username Akun Backend")
    const passInput = screen.getByLabelText("Kata Sandi Akun Backend")
    const submitBtn = screen.getByRole("button", { name: "Hubungkan Akun Backend" })
    expect(submitBtn).toBeDisabled()

    fireEvent.change(userInput, { target: { value: "user_1" } })
    expect(submitBtn).toBeDisabled()
    fireEvent.change(passInput, { target: { value: "rahasia123" } })
    expect(submitBtn).toBeEnabled()

    const listCallsBeforeSubmit = (api.listDrives as any).mock.calls.length
    fireEvent.click(submitBtn)

    await waitFor(() => {
      expect(api.configureFileManagerSource).toHaveBeenCalledWith({
        source: "backend",
        username: "user_1",
        password: "rahasia123",
        autoMount: true,
      })
    })

    await waitFor(() => {
      expect((api.listDrives as any).mock.calls.length).toBeGreaterThan(listCallsBeforeSubmit)
    })

    const monoUser = await screen.findByText("user_1")
    expect(monoUser).toHaveAttribute("title", "user_1")
    expect(screen.queryByText(/User ·/)).not.toBeInTheDocument()
    const switchBtn = screen.getByRole("button", { name: "Ganti Akun Backend" })
    expect(switchBtn).toBeInTheDocument()
    const accountCard = monoUser.closest(".rounded-card")
    expect(accountCard).not.toBeNull()
    expect(accountCard).toHaveClass("cursor-pointer", "hover:border-line-strong", "hover:bg-surface-sunken")

    // Ensure Web Files LaunchTile now routes to Backend File Manager
    const backendFilesTile = screen.getByText("Backend Files").closest("button")
    expect(backendFilesTile).not.toBeNull()
    fireEvent.click(backendFilesTile!)
    expect(api.openBackendFileManager).toHaveBeenCalledTimes(1)
    expect(api.openZimaFileManager).not.toHaveBeenCalled()

    // Clicking the Backend account card itself (or Ganti Akun Backend) reveals empty password field and Batal Ganti Akun
    fireEvent.click(accountCard!)
    const reopenedPass = await screen.findByLabelText("Kata Sandi Akun Backend")
    expect((reopenedPass as HTMLInputElement).value).toBe("")
    const cancelSwitchBtn = screen.getByRole("button", { name: "Batal Ganti Akun" })
    expect(cancelSwitchBtn).toBeInTheDocument()

    fireEvent.click(cancelSwitchBtn)
    await waitFor(() => {
      expect(screen.queryByLabelText("Kata Sandi Akun Backend")).not.toBeInTheDocument()
    })

    // Also verifies connected admin card without redundant role Chip
    cleanup()
    setupFilesView({
      language: "id",
      initialSource: {
        success: true,
        source: "backend",
        username: "admin",
        role: "admin",
        allowedDisks: ["DATA", "Media"],
        hasCredentials: true,
        needsAuth: false,
        backendOnline: true,
      },
    })
    const adminMono = await screen.findByText("admin")
    expect(adminMono).toHaveAttribute("title", "admin")
    expect(screen.queryByText("Admin")).not.toBeInTheDocument()
  })

  it("shows inline Backend login Card when needsAuth is true even if hasCredentials is true", async () => {
    setupFilesView({
      language: "id",
      initialSource: {
        success: false,
        source: "backend",
        hasCredentials: true,
        needsAuth: true,
        username: "user_1",
        backendOnline: true,
      },
    })

    const userInput = (await screen.findByLabelText("Username Akun Backend")) as HTMLInputElement
    expect(userInput.value).toBe("user_1")
    expect(screen.getByLabelText("Kata Sandi Akun Backend")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Hubungkan Akun Backend" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Ganti Akun Backend" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Batal Ganti Akun" })).not.toBeInTheDocument()
  })

  it("displays danger toast, keeps inline login Card focused on failed Backend login, and switches cleanly back to ZimaOS", async () => {
    const { api } = setupFilesView({
      language: "id",
      initialDrives: [],
      configureImpl: async (payload) => {
        if (payload.source === "backend") {
          return {
            success: false,
            source: "zimaos",
            hasCredentials: false,
            needsAuth: true,
            error: "Password salah",
          }
        }
        return {
          success: true,
          source: "zimaos",
          hasCredentials: false,
          smbMode: "zimaos",
          needsAuth: false,
        }
      },
    })

    const backendTab = await screen.findByRole("tab", { name: "Backend" })
    fireEvent.click(backendTab)

    expect(await screen.findByText("Belum Ada Partisi Penyimpanan Terdeteksi")).toBeInTheDocument()

    const userInput = screen.getByLabelText("Username Akun Backend")
    const passInput = screen.getByLabelText("Kata Sandi Akun Backend") as HTMLInputElement
    fireEvent.change(userInput, { target: { value: "admin" } })
    fireEvent.change(passInput, { target: { value: "salah" } })
    fireEvent.click(screen.getByRole("button", { name: "Hubungkan Akun Backend" }))

    await waitFor(() => {
      expect(screen.getByTestId("notice-spy")).toHaveTextContent("danger:")
      expect(screen.getByTestId("notice-spy")).toHaveTextContent("Password salah")
    })

    // Remains on Backend mode with inline login Card open and password cleared & focused
    expect(backendTab).toHaveAttribute("aria-selected", "true")
    expect(screen.getByRole("button", { name: "Hubungkan Akun Backend" })).toBeInTheDocument()
    expect(passInput.value).toBe("")
    expect(document.activeElement).toBe(passInput)

    // Switching back to ZimaOS calls configureFileManagerSource({ source: "zimaos", autoMount: true })
    const zimaTab = screen.getByRole("tab", { name: "ZimaOS" })
    fireEvent.click(zimaTab)

    await waitFor(() => {
      expect(api.configureFileManagerSource).toHaveBeenCalledWith({
        source: "zimaos",
        autoMount: true,
      })
    })
    expect(zimaTab).toHaveAttribute("aria-selected", "true")
  })

  it("forwards realApi getFileManagerSource, configureFileManagerSource, and openBackendFileManager via Tauri call_core_api", async () => {
    const invoke = vi.fn(async (cmd: string, args?: Record<string, unknown>) => {
      if (cmd === "call_core_api" && args?.endpoint === "smb/source") {
        return { success: true, source: "backend", username: "admin", role: "admin", allowedDisks: ["DATA"] }
      }
      return { success: true }
    })
    ;(window as any).__TAURI_INTERNALS__ = { invoke }

    const realApi = createRealApi()
    const status = await realApi.getFileManagerSource!()
    expect(status.source).toBe("backend")
    expect(invoke).toHaveBeenCalledWith("call_core_api", {
      endpoint: "smb/source",
      payload: { action: "get" },
    })

    await realApi.configureFileManagerSource!({
      source: "backend",
      username: "admin",
      password: "secret",
      autoMount: true,
    })
    expect(invoke).toHaveBeenCalledWith("call_core_api", {
      endpoint: "smb/source",
      payload: {
        action: "set",
        source: "backend",
        username: "admin",
        password: "secret",
        autoMount: true,
      },
    })

    const openRes = await realApi.openBackendFileManager!()
    expect(invoke).toHaveBeenCalledWith("open_backend_window")
    expect(openRes).toMatchObject({ success: true, url: "tauri://backend-window" })
  })

  it("renders connected root account card with hover classes and without redundant role Chip (WR-04)", async () => {
    setupFilesView({
      language: "id",
      initialSource: {
        success: true,
        source: "backend",
        username: "root",
        role: "root",
        allowedDisks: [],
        hasCredentials: true,
        needsAuth: false,
        backendOnline: true,
      },
    })

    const rootMono = await screen.findByText("root")
    expect(rootMono).toHaveAttribute("title", "root")
    expect(screen.queryByText("Admin")).not.toBeInTheDocument()
    expect(screen.queryByText(/User ·/i)).not.toBeInTheDocument()
    expect(rootMono.closest(".rounded-card")).toHaveClass(
      "cursor-pointer",
      "hover:border-line-strong",
      "hover:bg-surface-sunken",
    )
  })

  it("keeps Batal Ganti Akun visible when Ganti Akun Backend submission fails (WR-05)", async () => {
    setupFilesView({
      language: "id",
      initialSource: {
        success: true,
        source: "backend",
        username: "user_1",
        role: "user",
        allowedDisks: ["DATA"],
        hasCredentials: true,
        needsAuth: false,
        backendOnline: true,
      },
      configureImpl: async () => ({
        success: false,
        source: "zimaos",
        hasCredentials: false,
        needsAuth: true,
        error: "Password salah",
      }),
    })

    const switchBtn = await screen.findByRole("button", { name: "Ganti Akun Backend" })
    fireEvent.click(switchBtn)

    const userInput = await screen.findByLabelText("Username Akun Backend")
    const passInput = screen.getByLabelText("Kata Sandi Akun Backend")
    fireEvent.change(userInput, { target: { value: "other_user" } })
    fireEvent.change(passInput, { target: { value: "wrong_pw" } })
    fireEvent.click(screen.getByRole("button", { name: "Hubungkan Akun Backend" }))

    await waitFor(() => {
      expect(screen.getByTestId("notice-spy")).toHaveTextContent("danger:")
      expect(screen.getByTestId("notice-spy")).toHaveTextContent("Password salah")
    })

    const cancelBtn = screen.getByRole("button", { name: "Batal Ganti Akun" })
    expect(cancelBtn).toBeInTheDocument()

    fireEvent.click(cancelBtn)
    await waitFor(() => {
      expect(screen.queryByLabelText("Kata Sandi Akun Backend")).not.toBeInTheDocument()
    })
    expect(screen.getByText("user_1")).toBeInTheDocument()
    expect(screen.queryByText(/User ·/)).not.toBeInTheDocument()
  })

  it("shows danger toast on openBackendFileManager failure and removes redundant pywebview catch fallback (WR-05, WR-09)", async () => {
    const { api } = setupFilesView({
      language: "id",
      initialSource: {
        success: true,
        source: "backend",
        username: "admin",
        role: "admin",
        allowedDisks: ["DATA"],
        hasCredentials: true,
        needsAuth: false,
        backendOnline: true,
      },
    })

    api.openBackendFileManager = vi.fn(async () => ({
      success: false,
      error: "Backend tidak dapat dijangkau atau belum aktif.",
    }))

    const backendFilesTile = (await screen.findByText("Backend Files")).closest("button")
    expect(backendFilesTile).not.toBeNull()
    fireEvent.click(backendFilesTile!)

    await waitFor(() => {
      expect(screen.getByTestId("notice-spy")).toHaveTextContent(
        "danger:Backend tidak dapat dijangkau atau belum aktif.",
      )
    })
    expect(screen.getByTestId("notice-spy")).not.toHaveTextContent("Membuka Storage Explorer Backend")

    // Also verify realApi propagates Core HTTP 503 error & rejects without falling back to pywebview.api.open_backend_file_manager
    const pyOpenSpy = vi.fn(async () => {})
    ;(window as any).pywebview = { api: { open_backend_file_manager: pyOpenSpy } }
    try {
      const invokeErr = vi.fn(async () => {
        throw new Error("Core service offline")
      })
      ;(window as any).__TAURI_INTERNALS__ = { invoke: invokeErr }
      const realApi = createRealApi()
      const errRes = await realApi.openBackendFileManager!()
      expect(invokeErr).toHaveBeenCalledWith("open_backend_window")
      expect(errRes).toEqual({ success: false, error: "Core service offline" })
      expect(pyOpenSpy).not.toHaveBeenCalled()

      const invokeUnreachable = vi.fn(async () => {
        throw new Error("Backend tidak dapat dijangkau atau belum aktif.")
      })
      ;(window as any).__TAURI_INTERNALS__ = { invoke: invokeUnreachable }
      const res503 = await realApi.openBackendFileManager!()
      expect(invokeUnreachable).toHaveBeenCalledWith("open_backend_window")
      expect(res503).toEqual({
        success: false,
        error: "Backend tidak dapat dijangkau atau belum aktif.",
      })
      expect(pyOpenSpy).not.toHaveBeenCalled()

      delete (window as any).__TAURI_INTERNALS__
      const nonTauriRes = await realApi.openBackendFileManager!()
      expect(nonTauriRes).toEqual({
        success: false,
        error: "Jendela Backend native hanya tersedia di aplikasi Desktop Tauri.",
      })
      expect(pyOpenSpy).not.toHaveBeenCalled()
    } finally {
      delete (window as any).pywebview
    }
  })
})

describe("Phase 07 SMB stability, adaptive polling, preflight & --no-tun (SMBS-02, SMBS-03, SMBS-06)", () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    vi.useRealTimers()
    cleanup()
    vi.restoreAllMocks()
    localStorage.clear()
    try {
      Object.defineProperty(document, "hidden", { configurable: true, value: false })
    } catch {}
  })

  it("polls Backend source at 25s (not 3s), pauses when document.hidden, and refreshes on visibilitychange", async () => {
    vi.useFakeTimers()
    let isHidden = false
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => isHidden,
    })

    const { api } = setupFilesView({
      language: "id",
      initialSource: {
        success: true,
        source: "backend",
        username: "admin",
        role: "admin",
        allowedDisks: ["DATA"],
        hasCredentials: true,
        needsAuth: false,
        backendOnline: true,
      },
    })

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })

    const getSourceSpy = api.getFileManagerSource as ReturnType<typeof vi.fn>
    const listDrivesSpy = api.listDrives as ReturnType<typeof vi.fn>
    const sourceCountAfterMount = getSourceSpy.mock.calls.length
    expect(sourceCountAfterMount).toBe(1)

    // Advancing 10s must trigger 0 Backend source polls (not 3s!), 1 drive refresh
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(getSourceSpy.mock.calls.length).toBe(1)

    // Advancing to 25s triggers 1 Backend source poll
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000)
    })
    expect(getSourceSpy.mock.calls.length).toBe(2)

    // While hidden, advancing 60s triggers 0 source polls and 0 drive polls
    isHidden = true
    const hiddenSourceBaseline = getSourceSpy.mock.calls.length
    const hiddenDrivesBaseline = listDrivesSpy.mock.calls.length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
    })
    expect(getSourceSpy.mock.calls.length).toBe(hiddenSourceBaseline)
    expect(listDrivesSpy.mock.calls.length).toBe(hiddenDrivesBaseline)

    // Returning visible triggers immediate catch-up refresh
    isHidden = false
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"))
      await Promise.resolve()
    })
    expect(getSourceSpy.mock.calls.length).toBe(hiddenSourceBaseline + 1)
    expect(listDrivesSpy.mock.calls.length).toBe(hiddenDrivesBaseline + 1)
  })

  it("shows danger preflight toast on FilesView, HomeView onOpenExplorer, and realApi failure", async () => {
    const errMsg = "Host SMB (10.126.126.1:445) tidak merespons"
    const { api } = setupFilesView({
      language: "id",
      fileManagerClickTarget: "zimaos",
      initialDrives: [{ letter: "Z", name: "DATA", free: "10 GB", total: "100 GB", usedPct: 90, mounted: true }],
    })

    api.openDrive = vi.fn(async () => ({ success: false, error: errMsg }))
    api.openUnc = vi.fn(async () => ({ success: false, error: errMsg }))
    api.openFileExplorer = vi.fn(async () => ({ success: false, error: errMsg }))

    const driveCard = await screen.findByText("Drive Z:")
    fireEvent.click(driveCard)
    await waitFor(() => {
      expect(screen.getByTestId("notice-spy")).toHaveTextContent(`danger:${errMsg}`)
    })
    expect(screen.getByTestId("notice-spy")).not.toHaveTextContent("Membuka Windows File Explorer")

    const uncBtn = screen.getByTitle(/Open Root UNC/i)
    fireEvent.click(uncBtn)
    await waitFor(() => {
      expect(screen.getByTestId("notice-spy")).toHaveTextContent(`danger:${errMsg}`)
    })

    const feTile = screen.getByText("File Explorer").closest("button")!
    fireEvent.click(feTile)
    await waitFor(() => {
      expect(screen.getByTestId("notice-spy")).toHaveTextContent(`danger:${errMsg}`)
    })

    // Also verify HomeView onOpenExplorer (api.openFileManager)
    cleanup()
    const homeApi = createMockApi()
    const baseHomeLoad = homeApi.loadSettings.bind(homeApi)
    homeApi.loadSettings = vi.fn(async () => ({ ...(await baseHomeLoad()), firstRunSetup: false, language: "id" as const }))
    homeApi.subscribeMetrics = vi.fn(() => () => {}) as unknown as CompanionApi["subscribeMetrics"]
    homeApi.subscribePower = vi.fn((cb) => {
      cb("online")
      return () => {}
    }) as unknown as CompanionApi["subscribePower"]
    homeApi.openFileManager = vi.fn(async () => ({ success: false, error: errMsg }))
    setCompanionApi(homeApi)

    render(
      <NoticeProvider>
        <CompanionStoreProvider>
          <NoticeSpy />
          <HomeView {...({ go: vi.fn() } as any)} />
        </CompanionStoreProvider>
      </NoticeProvider>,
    )

    const explorerBtn = await screen.findByTitle(/Kelola partisi disk & storage SMB/i, {}, { timeout: 2500 })
    fireEvent.click(explorerBtn)
    await waitFor(() => {
      expect(screen.getByTestId("notice-spy")).toHaveTextContent(`danger:${errMsg}`)
    })

    // Verify realApi propagates { success: false, error } from pywebview API
    ;(window as any).pywebview = {
      api: {
        open_drive: vi.fn(async () => ({ success: false, error: errMsg })),
        open_unc: vi.fn(async () => ({ success: false, error: errMsg })),
        open_file_manager: vi.fn(async () => ({ success: false, error: errMsg })),
      },
    }
    try {
      const realApi = createRealApi()
      expect(await realApi.openDrive("Z:")).toMatchObject({ success: false, error: errMsg })
      expect(await realApi.openUnc()).toMatchObject({ success: false, error: errMsg })
      expect(await realApi.openFileManager()).toMatchObject({ success: false, error: errMsg })
    } finally {
      delete (window as any).pywebview
    }
  })

  it("renders compact Zero-Overhaul --no-tun warning Card only when easytierNoTun is true", async () => {
    setupFilesView({
      language: "id",
      initialSource: {
        success: true,
        source: "zimaos",
        hasCredentials: false,
        easytierNoTun: true,
        tunActive: false,
        smbWarning: "EasyTier berjalan dalam mode --no-tun (adapter Wintun tidak aktif).",
      },
    })

    const warnCard = await screen.findByTestId("easytier-no-tun-warning")
    expect(warnCard).toHaveTextContent(/Wintun|--no-tun/i)

    cleanup()
    setupFilesView({
      language: "id",
      initialSource: {
        success: true,
        source: "zimaos",
        hasCredentials: false,
        easytierNoTun: false,
        tunActive: true,
      },
    })
    await screen.findByText("ZimaOS Files")
    expect(screen.queryByTestId("easytier-no-tun-warning")).not.toBeInTheDocument()
  })

  it("throttles getServerDetails in store.tsx to >=12s & skips hidden tab while keeping 4s Syncthing milestone cadence", async () => {
    vi.useFakeTimers()
    let isHidden = false
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => isHidden,
    })

    const storeApi = createMockApi()
    const baseLoad = storeApi.loadSettings.bind(storeApi)
    storeApi.loadSettings = vi.fn(async () => ({ ...(await baseLoad()), firstRunSetup: false, language: "id" as const }))
    storeApi.subscribeMetrics = vi.fn(() => () => {}) as unknown as CompanionApi["subscribeMetrics"]
    storeApi.subscribePower = vi.fn((cb) => {
      cb("online")
      return () => {}
    }) as unknown as CompanionApi["subscribePower"]

    const getDetailsSpy = vi.fn(async () => ({
      activeId: "srv_1",
      activeName: "Server",
      activeRoute: "lan",
      routes: [{ id: "lan", name: "LAN", url: "http://127.0.0.1:80", active: true }],
      activeProfile: "Admin",
      profiles: ["Admin"],
      uptimeStr: "1d",
    }))
    const getSyncthingSpy = vi.fn(async () => [])
    storeApi.getServerDetails = getDetailsSpy as unknown as CompanionApi["getServerDetails"]
    storeApi.getSyncthingTasks = getSyncthingSpy as unknown as CompanionApi["getSyncthingTasks"]

    setCompanionApi(storeApi)
    render(
      <NoticeProvider>
        <CompanionStoreProvider>
          <div data-testid="store-mounted" />
        </CompanionStoreProvider>
      </NoticeProvider>,
    )

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(getDetailsSpy).toHaveBeenCalledTimes(1)

    // 8s later (2 ticks of 4s): Syncthing tasks run twice, getServerDetails stays throttled at 1!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8_000)
    })
    expect(getSyncthingSpy).toHaveBeenCalledTimes(2)
    expect(getDetailsSpy).toHaveBeenCalledTimes(1)

    // At 12s (3rd tick of 4s): getServerDetails fires once more (total 2), Syncthing fires 3rd time
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4_000)
    })
    expect(getSyncthingSpy).toHaveBeenCalledTimes(3)
    expect(getDetailsSpy).toHaveBeenCalledTimes(2)

    // Hidden tab skips getServerDetails even across 16s, while Syncthing milestone continues
    isHidden = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(16_000)
    })
    expect(getDetailsSpy).toHaveBeenCalledTimes(2)
    expect(getSyncthingSpy.mock.calls.length).toBeGreaterThanOrEqual(7)
  })

  it("re-syncs getFileManagerSource when activeServerId changes or myserver:refresh fires", async () => {
    let emitMetrics: ((m: Record<string, unknown>) => void) | null = null
    let currentServer: FileManagerSourceStatus = {
      success: true,
      source: "backend",
      hasCredentials: false,
      backendOnline: true,
      smbMode: "backend",
      needsAuth: true,
      username: "user_srv1",
    }

    const api = createMockApi()
    const baseLoad = api.loadSettings.bind(api)
    api.loadSettings = vi.fn(async () => ({
      ...(await baseLoad()),
      firstRunSetup: false,
      language: "id" as const,
      fileManagerClickTarget: "explorer" as const,
    }))
    api.subscribeMetrics = vi.fn((cb) => {
      emitMetrics = cb as unknown as (m: Record<string, unknown>) => void
      cb({
        isOnline: true,
        isLoading: false,
        activeServerId: "srv_1",
        serverName: "Server 1",
        serverUrl: "http://10.126.126.1:80",
        cpu: 10,
        ram: 20,
        disk: 30,
        downloadBps: 0,
        uploadBps: 0,
        smbSyncing: false,
      } as never)
      return () => {}
    }) as unknown as CompanionApi["subscribeMetrics"]
    api.subscribePower = vi.fn((cb) => {
      cb("online")
      return () => {}
    }) as unknown as CompanionApi["subscribePower"]
    api.getServerDetails = vi.fn(async () => ({
      serverId: "srv_1",
      serverName: "Server 1",
      activeHost: "10.126.126.1",
      activeRoute: "easytier",
      routes: [{ id: "easytier", name: "EasyTier", url: "http://10.126.126.1:80", active: true }],
      activeProfile: "Admin",
      profiles: ["Admin"],
      uptimeStr: "1d",
    })) as unknown as CompanionApi["getServerDetails"]
    api.listDrives = vi.fn(async () => [])
    api.getFileManagerSource = vi.fn(async () => ({ ...currentServer }))

    setCompanionApi(api)
    render(
      <NoticeProvider>
        <CompanionStoreProvider>
          <FilesView />
        </CompanionStoreProvider>
      </NoticeProvider>,
    )

    // Initially srv_1 requires auth -> login form shown
    await screen.findByLabelText(/Username Akun Backend/i)
    const callsBeforeSwitch = (api.getFileManagerSource as ReturnType<typeof vi.fn>).mock.calls.length
    expect(callsBeforeSwitch).toBeGreaterThanOrEqual(1)

    // Switch to srv_2 which already has saved backend credentials
    currentServer = {
      success: true,
      source: "backend",
      hasCredentials: true,
      backendOnline: true,
      smbMode: "backend",
      needsAuth: false,
      username: "alice",
      role: "admin",
    }
    act(() => {
      emitMetrics?.({
        isOnline: true,
        isLoading: false,
        activeServerId: "srv_2",
        serverName: "Server 2",
        serverUrl: "http://10.126.126.1:80",
        cpu: 15,
        ram: 25,
        disk: 35,
        downloadBps: 0,
        uploadBps: 0,
        smbSyncing: false,
      })
    })

    await waitFor(() => {
      expect((api.getFileManagerSource as ReturnType<typeof vi.fn>).mock.calls.length).toBeGreaterThan(
        callsBeforeSwitch,
      )
      expect(screen.queryByLabelText(/Username Akun Backend/i)).not.toBeInTheDocument()
      expect(screen.getByText(/alice/)).toBeInTheDocument()
    })

    // Trigger myserver:refresh and confirm it re-fetches source state
    const callsBeforeRefresh = (api.getFileManagerSource as ReturnType<typeof vi.fn>).mock.calls.length
    currentServer = {
      ...currentServer,
      username: "alice_refreshed",
    }
    act(() => {
      window.dispatchEvent(new Event("myserver:refresh"))
    })

    await waitFor(() => {
      expect((api.getFileManagerSource as ReturnType<typeof vi.fn>).mock.calls.length).toBeGreaterThan(
        callsBeforeRefresh,
      )
      expect(screen.getByText(/alice_refreshed/)).toBeInTheDocument()
    })
  })
})
