import React from "react"
import "@testing-library/jest-dom/vitest"
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { createMockApi, setCompanionApi, type CompanionApi } from "../api"
import { CompanionStoreProvider, NoticeProvider } from "../store"
import SettingsView from "../views/SettingsView"
import BackupView from "../views/BackupView"
import SyncthingSettingsView from "../views/SyncthingSettingsView"
import SkeuoMatrixGrid from "../SkeuoMatrixGrid"

function wrap(ui: React.ReactElement) {
  return (
    <NoticeProvider>
      <CompanionStoreProvider>{ui}</CompanionStoreProvider>
    </NoticeProvider>
  )
}

describe("Phases 1-3: Beta OTA Toggle, Data & Maintenance, Backup dot-3, and Syncthing 80/20", () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    setCompanionApi(createMockApi())
  })

  it("renders Beta update toggle and Data & Maintenance (.zip) in SettingsView without .bak tag", async () => {
    const saved: any[] = []
    const base = createMockApi()
    const api: CompanionApi = {
      ...base,
      loadSettings: vi.fn(async () => ({
        ...(await base.loadSettings()),
        firstRunSetup: false,
        language: "en" as const,
        useBetaUpdates: false,
      })),
      saveSettings: vi.fn(async (s) => {
        saved.push(s)
      }),
    }
    setCompanionApi(api)

    render(wrap(<SettingsView />))
    await waitFor(() => expect(api.loadSettings).toHaveBeenCalled())

    const betaToggle = screen.getByTestId("toggle-beta-updates")
    fireEvent.click(betaToggle)
    await waitFor(() => expect(saved.some((s) => s.useBetaUpdates === true)).toBe(true))

    expect(screen.getByText(/Data & Maintenance/i)).toBeInTheDocument()
    expect(screen.queryByText(".bak")).not.toBeInTheDocument()
  })

  it("navigates to backup_settings when clicking Backup card dot-3 in SkeuoMatrixGrid", () => {
    const go = vi.fn()
    const { container } = render(
      <SkeuoMatrixGrid isOnline={true} go={go} onOpenExplorer={() => {}} />,
    )
    const dot3 = container.querySelector("#btn-dot3-backup")
    expect(dot3).not.toBeNull()
    fireEvent.click(dot3!)
    expect(go).toHaveBeenCalledWith("backup_settings")
  })

  it("renders SyncthingSettingsView and triggers bulk disable auto-accept", async () => {
    const disableAll = vi.fn(async () => ({ success: true, updated: 2 }))
    const base = createMockApi()
    setCompanionApi({
      ...base,
      loadSettings: vi.fn(async () => ({ ...(await base.loadSettings()), firstRunSetup: false, language: "en" as const })),
      disableAllSyncthingAutoAccept: disableAll,
    })

    render(wrap(<SyncthingSettingsView go={() => {}} />))
    const btn = await screen.findByTestId("bulk-disable-auto-accept")
    fireEvent.click(btn)
    await waitFor(() => expect(disableAll).toHaveBeenCalledWith("both"))
  })

  it("renders BackupView with Local/Server tabs, Pending Folder, 3-row folder card, and QR modal", async () => {
    const base = createMockApi()
    setCompanionApi({
      ...base,
      loadSettings: vi.fn(async () => ({ ...(await base.loadSettings()), firstRunSetup: false, language: "en" as const })),
      getSyncthingFullStatus: vi.fn(async () => ({
        local: {
          online: true,
          device_id: "LOCAL-DEVICE-ID-12345",
          devices: [
            { deviceID: "SERVER-ID-999", name: "ZimaServer", connected: true, autoAcceptFolders: false },
          ],
          folders: [
            { id: "f-docs", label: "Work Documents", path: "C:/Users/me/Docs", type: "sendreceive", state: "idle", percentage: 100 },
          ],
          pending_devices: {},
          pending_folders: {
            "f-photos": { offeredBy: { "SERVER-ID-999": { label: "Family Photos" } } },
          },
          metrics: { active: false, direction: "none", percentage: 100, completed_files: 0, total_files: 0, errors: 0, in_speed: "0 B/s", out_speed: "0 B/s", state: "Idle" },
        },
        server: {
          online: true,
          device_id: "SERVER-ID-999",
          devices: [],
          folders: [
            { id: "s-media", label: "Server Media", path: "/DATA/Media", type: "receiveonly", state: "idle", percentage: 100 },
          ],
          pending_devices: {},
          pending_folders: {},
          metrics: { active: false, direction: "none", percentage: 100, completed_files: 0, total_files: 0, errors: 0, in_speed: "0 B/s", out_speed: "0 B/s", state: "Idle" },
        },
        daemon: { running: true, port: "8384", has_binary: true, binary_path: "syncthing.exe" },
        paired: true,
        last_update: Date.now(),
      })),
    })

    render(wrap(<BackupView go={() => {}} />))
    expect(await screen.findByTestId("st-folder-card-f-docs")).toBeInTheDocument()
    expect(screen.getByTestId("st-pending-folder-f-photos")).toBeInTheDocument()

    // Switch to Server tab
    fireEvent.click(screen.getByTestId("st-tab-server"))
    expect(await screen.findByTestId("st-folder-card-s-media")).toBeInTheDocument()

    // Open QR modal
    fireEvent.click(screen.getByTestId("st-open-qr"))
    expect(await screen.findByText(/Device ID QR Code/i)).toBeInTheDocument()
  })
})
