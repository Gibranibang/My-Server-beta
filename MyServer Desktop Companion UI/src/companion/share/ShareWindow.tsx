import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react"
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  ChevronDown,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  FileText,
  Folder,
  Inbox,
  Link2,
  LoaderCircle,
  Lock,
  Monitor,
  RefreshCw,
  Smartphone,
  Trash2,
  UserPlus,
  Users,
  X,
  Zap,
} from "lucide-react"
import { getCompanionApi } from "../api"
import { assets } from "../assets"
import { getTranslation, type Language } from "../i18n"
import type {
  AccountShareItem,
  InternalShareRole,
  MaxUploadMbPreset,
  PublicShareItem,
  PublicShareRole,
  ShareAccountCandidate,
  ShareDeviceTarget,
  ShareErrorCode,
  ShareTargetInfo,
} from "../types"
import { Button, Chip, IconBadge, Mono, SectionLabel, StatusDot, TextAction, cx } from "../ui"
import { QrCodeSvg } from "./QrCodeSvg"

export interface ShareWindowProps {
  initialTarget?: ShareTargetInfo | null
}

type ShareTab = "public" | "accounts"
type ExpiryMode = "unlimited" | "1h" | "24h" | "168h" | "custom"

type ShareToast = {
  text: string
  tone: "info" | "success" | "error" | "warning"
} | null

function backdropFor(theme: "dark" | "light", isOffline: boolean): string {
  if (theme === "light") return isOffline ? assets.flyoutBgLightOffline : assets.flyoutBgLight
  return isOffline ? assets.flyoutBgDarkOffline : assets.flyoutBgDark
}

function isValidHttpUrl(raw: string): boolean {
  const trimmed = raw.trim()
  if (!trimmed) return true
  if (!/^https?:\/\/\S+$/i.test(trimmed)) return false
  try {
    const parsed = new URL(trimmed)
    return parsed.protocol === "http:" || parsed.protocol === "https:"
  } catch {
    return false
  }
}

function isValidCustomHours(raw: string): boolean {
  const trimmed = raw.trim()
  if (!/^\d+$/.test(trimmed)) return false
  const n = Number(trimmed)
  return Number.isInteger(n) && n >= 1 && n <= 8760
}

function isValidCustomMaxMb(raw: string): boolean {
  const trimmed = raw.trim()
  if (!/^\d+$/.test(trimmed)) return false
  const n = Number(trimmed)
  return Number.isInteger(n) && n >= 1 && n <= 102400
}

function formatExpiryLabel(expiresAt: string, language: Language): string {
  const ms = Date.parse(expiresAt)
  if (!Number.isFinite(ms)) return expiresAt
  const diffMs = Math.max(0, ms - Date.now())
  const hours = diffMs / 3600000
  if (hours < 48) {
    const rounded = Math.max(1, Math.round(hours))
    return language === "id" ? `${rounded} jam` : `${rounded}h`
  }
  const days = Math.max(1, Math.round(hours / 24))
  return language === "id" ? `${days} hari` : `${days}d`
}

function mapShareErrorMessage(
  code: ShareErrorCode | string | undefined,
  fallback: string | undefined,
  t: (key: string, fallbackText?: string) => string,
): string {
  switch (code) {
    case "LOCAL_DRIVE":
      return t("share_err_local_drive")
    case "FOREIGN_NAS":
      return t("share_err_foreign_nas")
    case "SHARE_NOT_MOUNTED_IN_BACKEND":
      return t("share_err_unmounted")
    case "MULTI_ITEM_DROP":
      return t("share_err_multi_item")
    case "SERVER_OFFLINE":
    case "BACKEND_OFFLINE":
      return t("share_err_offline")
    case "UNAUTHENTICATED_SESSION":
      return t("share_err_unauthenticated")
    case "FORBIDDEN_PATH":
      return t("share_err_forbidden")
    case "INVALID_PATH":
      return t("share_err_invalid_path")
    default:
      return fallback && fallback.trim() ? fallback : t("share_active_fetch_error")
  }
}

export function ShareWindow({ initialTarget }: ShareWindowProps = {}) {
  const [theme, setTheme] = useState<"dark" | "light">("dark")
  const [language, setLanguage] = useState<Language>("en")
  const [isOnline, setIsOnline] = useState<boolean>(true)
  const [target, setTarget] = useState<ShareTargetInfo | null>(initialTarget ?? null)
  const [targetLoading, setTargetLoading] = useState<boolean>(!initialTarget)
  const [targetError, setTargetError] = useState<string | null>(null)

  const [activeTab, setActiveTab] = useState<ShareTab>("public")
  const [sendBusy, setSendBusy] = useState<"mobile" | "quick" | "copy" | null>(null)
  const [showDevicePicker, setShowDevicePicker] = useState<boolean>(false)
  const [deviceTargetsLoading, setDeviceTargetsLoading] = useState<boolean>(false)
  const [deviceTargetsOffline, setDeviceTargetsOffline] = useState<boolean>(false)
  const [deviceTargetsError, setDeviceTargetsError] = useState<string | null>(null)
  const [ownDevices, setOwnDevices] = useState<ShareDeviceTarget[]>([])
  const [otherAccounts, setOtherAccounts] = useState<Array<{ username: string; devices: ShareDeviceTarget[] }>>([])
  const [sendingDeviceKey, setSendingDeviceKey] = useState<string | null>(null)
  const [collapsedOtherAccounts, setCollapsedOtherAccounts] = useState<Record<string, boolean>>({})

  const [publicRole, setPublicRole] = useState<PublicShareRole>("viewer")
  const [maxSizeMode, setMaxSizeMode] = useState<MaxUploadMbPreset>("unlimited")
  const [customMaxMb, setCustomMaxMb] = useState("250")
  const [password, setPassword] = useState("")
  const [showPassword, setShowPassword] = useState(false)
  const [expiryMode, setExpiryMode] = useState<ExpiryMode>("unlimited")
  const [customHours, setCustomHours] = useState("48")

  const [isAdmin, setIsAdmin] = useState<boolean | null>(null)
  const [publicBaseUrl, setPublicBaseUrl] = useState("")
  const [baseUrlError, setBaseUrlError] = useState<string | null>(null)
  const [savingBaseUrl, setSavingBaseUrl] = useState(false)

  const [creating, setCreating] = useState(false)
  const [justCopied, setJustCopied] = useState(false)
  const [generatedLink, setGeneratedLink] = useState<{
    token: string
    url: string
    isLanFallback: boolean
    copied: boolean
  } | null>(null)

  const [shares, setShares] = useState<PublicShareItem[]>([])
  const [sharesLoading, setSharesLoading] = useState<boolean>(false)
  const [sharesError, setSharesError] = useState<string | null>(null)
  const [revokeConfirmToken, setRevokeConfirmToken] = useState<string | null>(null)
  const [revokingToken, setRevokingToken] = useState<string | null>(null)

  const [accountCandidates, setAccountCandidates] = useState<ShareAccountCandidate[]>([])
  const [accountShares, setAccountShares] = useState<AccountShareItem[]>([])
  const [callerRole, setCallerRole] = useState<string>("")
  const [accountsLoading, setAccountsLoading] = useState<boolean>(false)
  const [accountsError, setAccountsError] = useState<string | null>(null)
  const [selectedAccount, setSelectedAccount] = useState<string>("")
  const [accountRole, setAccountRole] = useState<InternalShareRole>("viewer")
  const [grantingAccount, setGrantingAccount] = useState<boolean>(false)
  const [updatingGrantId, setUpdatingGrantId] = useState<number | null>(null)
  const [removeConfirmGrantId, setRemoveConfirmGrantId] = useState<number | null>(null)
  const [removingGrantId, setRemovingGrantId] = useState<number | null>(null)

  const [toast, setToast] = useState<ShareToast>(null)
  const toastTimerRef = useRef<number | null>(null)
  const copiedTimerRef = useRef<number | null>(null)
  const currentTargetRelRef = useRef<string | null>(initialTarget?.canonical_rel ?? null)
  const publicTabBtnRef = useRef<HTMLButtonElement | null>(null)
  const accountsTabBtnRef = useRef<HTMLButtonElement | null>(null)

  const passwordId = useId()
  const baseUrlId = useId()
  const accountSelectId = useId()
  const publicTabId = useId()
  const accountsTabId = useId()
  const publicPanelId = useId()
  const accountsPanelId = useId()
  const t = useMemo(() => getTranslation(language), [language])
  const tRef = useRef(t)
  tRef.current = t
  const fetchSeqRef = useRef(0)
  const accountFetchSeqRef = useRef(0)

  const showToast = useCallback((text: string, tone: "info" | "success" | "error" | "warning" = "info") => {
    setToast({ text, tone })
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current)
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToast(null)
      toastTimerRef.current = null
    }, 3200)
  }, [])

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current)
      if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current)
    }
  }, [])

  // Sync theme and language once on mount (never invokes setWizardMode or 4s telemetry polling)
  useEffect(() => {
    let active = true
    void getCompanionApi()
      .loadSettings()
      .then((s) => {
        if (!active || !s) return
        setTheme(s.theme === "light" ? "light" : "dark")
        setLanguage(s.language === "id" ? "id" : "en")
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [])

  // Hydrate initial target from Tauri ShareWindowState or ?path= query param
  useEffect(() => {
    if (initialTarget) {
      currentTargetRelRef.current = initialTarget.canonical_rel
      setTarget(initialTarget)
      setTargetLoading(false)
      setTargetError(null)
      return
    }

    let active = true
    const api = getCompanionApi()

    async function hydrateTarget() {
      setTargetLoading(true)
      setTargetError(null)
      try {
        const winTarget = await api.getShareWindowTarget()
        if (!active) return
        if (winTarget && winTarget.canonical_rel) {
          currentTargetRelRef.current = winTarget.canonical_rel
          setTarget(winTarget)
          setTargetLoading(false)
          return
        }

        const params = typeof window !== "undefined" ? new URLSearchParams(window.location.search) : null
        const rawPath = params?.get("path")
        if (rawPath) {
          const resolved = await api.resolveSharePath(rawPath)
          if (!active) return
          if (resolved.ok && resolved.target) {
            currentTargetRelRef.current = resolved.target.canonical_rel
            setTarget(resolved.target)
            setTargetLoading(false)
            return
          }
          if (resolved.code === "SERVER_OFFLINE" || resolved.code === "BACKEND_OFFLINE") {
            setIsOnline(false)
          }
          setTargetError(mapShareErrorMessage(resolved.code, resolved.message, tRef.current))
          setTargetLoading(false)
          return
        }

        setTargetLoading(false)
      } catch (err) {
        if (!active) return
        setTargetError(err instanceof Error ? err.message : tRef.current("share_win_no_target"))
        setTargetLoading(false)
      }
    }

    void hydrateTarget()
    return () => {
      active = false
    }
  }, [initialTarget])

  const fetchShares = useCallback(
    async (activeTarget: ShareTargetInfo | null) => {
      if (!activeTarget) return
      const seq = ++fetchSeqRef.current
      setSharesLoading(true)
      setSharesError(null)
      try {
        const res = await getCompanionApi().listShares({
          serverId: activeTarget.server_id,
          targetPath: activeTarget.canonical_rel,
        })
        if (seq !== fetchSeqRef.current) return
        if (res.success) {
          setIsOnline(true)
          setShares(Array.isArray(res.shares) ? res.shares : [])
          setIsAdmin(res.is_admin === true)
          setPublicBaseUrl(typeof res.public_base_url === "string" ? res.public_base_url : "")
          setBaseUrlError(null)
        } else {
          setIsAdmin(false)
          setShares([])
          setSharesError(res.error || tRef.current("share_active_fetch_error"))
        }
      } catch (err) {
        if (seq !== fetchSeqRef.current) return
        setIsAdmin(false)
        setShares([])
        setSharesError(err instanceof Error ? err.message : tRef.current("share_active_fetch_error"))
      } finally {
        if (seq === fetchSeqRef.current) {
          setSharesLoading(false)
        }
      }
    },
    [],
  )

  const fetchAccountData = useCallback(
    async (activeTarget: ShareTargetInfo | null) => {
      if (!activeTarget) return
      const seq = ++accountFetchSeqRef.current
      setAccountsLoading(true)
      setAccountsError(null)
      try {
        const api = getCompanionApi()
        const [candRes, listRes] = await Promise.all([
          api.listShareAccountCandidates(activeTarget.server_id),
          api.listAccountShares(activeTarget.canonical_rel, activeTarget.server_id),
        ])
        if (seq !== accountFetchSeqRef.current) return
        if (candRes.success) {
          setAccountCandidates(Array.isArray(candRes.accounts) ? candRes.accounts : [])
        } else {
          setAccountCandidates([])
        }
        if (listRes.success) {
          setAccountShares(Array.isArray(listRes.shares) ? listRes.shares : [])
          setCallerRole(typeof listRes.caller_role === "string" ? listRes.caller_role : "")
          setAccountsError(null)
        } else {
          setAccountShares([])
          setCallerRole("")
          setAccountsError(listRes.error || tRef.current("share_acct_fetch_error"))
        }
      } catch (err) {
        if (seq !== accountFetchSeqRef.current) return
        setAccountCandidates([])
        setAccountShares([])
        setCallerRole("")
        setAccountsError(err instanceof Error ? err.message : tRef.current("share_acct_fetch_error"))
      } finally {
        if (seq === accountFetchSeqRef.current) {
          setAccountsLoading(false)
        }
      }
    },
    [],
  )

  useEffect(() => {
    if (!target || target.is_local_only) return
    void fetchShares(target)
    void fetchAccountData(target)
  }, [target, fetchShares, fetchAccountData])

  // Re-target in-place when Tauri reuses an already-open share-window without re-centering
  useEffect(() => {
    const onShareTarget = (event: Event) => {
      const detail = (event as CustomEvent<ShareTargetInfo>).detail
      if (!detail || typeof detail !== "object" || !detail.canonical_rel) return
      const changed = currentTargetRelRef.current !== detail.canonical_rel
      currentTargetRelRef.current = detail.canonical_rel
      setTarget(detail)
      setTargetLoading(false)
      setTargetError(null)
      setRevokeConfirmToken(null)
      if (changed) {
        setActiveTab("public")
        setShowDevicePicker(false)
        setDeviceTargetsError(null)
        setPublicRole("viewer")
        setMaxSizeMode("unlimited")
        setCustomMaxMb("250")
        setGeneratedLink(null)
        setJustCopied(false)
        setPassword("")
        setShowPassword(false)
        setExpiryMode("unlimited")
        setCustomHours("48")
        setBaseUrlError(null)
        setSelectedAccount("")
        setAccountRole("viewer")
        setRemoveConfirmGrantId(null)
      }
    }

    window.addEventListener("myserver:share-target", onShareTarget)
    return () => {
      window.removeEventListener("myserver:share-target", onShareTarget)
    }
  }, [])

  // Escape closes inline device picker first, otherwise closes share-window
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (showDevicePicker) {
          setShowDevicePicker(false)
          return
        }
        void getCompanionApi().closeShareWindow().catch(() => undefined)
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [showDevicePicker])

  const handleHeaderMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    const el = e.target as HTMLElement
    if (el.closest("button, input, select, textarea, a")) return
    void getCompanionApi().startDrag().catch(() => undefined)
  }

  const effectivePublicRole: PublicShareRole = target?.is_dir ? publicRole : "viewer"
  const isCustomExpiryValid = expiryMode !== "custom" || isValidCustomHours(customHours)
  const isCustomMaxSizeValid =
    effectivePublicRole !== "editor" || maxSizeMode !== "custom" || isValidCustomMaxMb(customMaxMb)
  const effectiveMaxUploadMb: number | null = useMemo(() => {
    if (effectivePublicRole !== "editor") return null
    if (maxSizeMode === "unlimited") return null
    if (maxSizeMode === "custom") {
      return isValidCustomMaxMb(customMaxMb) ? Number.parseInt(customMaxMb.trim(), 10) : null
    }
    return Number.parseInt(maxSizeMode, 10)
  }, [effectivePublicRole, maxSizeMode, customMaxMb])

  const canGrantAdmin = Boolean(target?.is_dir) && (
    callerRole
      ? callerRole === "system_admin" || callerRole === "owner" || callerRole === "administrator"
      : isAdmin === true
  )
  const effectiveAccountRole: InternalShareRole = target?.is_dir
    ? accountRole === "administrator" && !canGrantAdmin
      ? "viewer"
      : accountRole
    : "viewer"

  const availableCandidates = useMemo(() => {
    const granted = new Set(accountShares.map((s) => s.grantee_username.toLowerCase()))
    return accountCandidates.filter((c) => !granted.has(c.username.toLowerCase()))
  }, [accountCandidates, accountShares])

  const handleSaveBaseUrl = async () => {
    if (savingBaseUrl || isAdmin !== true) return
    const trimmed = publicBaseUrl.trim()
    if (!isValidHttpUrl(trimmed)) {
      setBaseUrlError(t("share_public_base_invalid"))
      return
    }
    setBaseUrlError(null)
    setSavingBaseUrl(true)
    try {
      const res = await getCompanionApi().updateShareSettings(trimmed, target?.server_id)
      if (res.success) {
        const saved = typeof res.public_base_url === "string" ? res.public_base_url : trimmed.replace(/\/+$/, "")
        setPublicBaseUrl(saved)
        showToast(t("share_public_base_saved"), "success")
        if (target) {
          void fetchShares(target)
        }
      } else {
        const errMsg = res.error || t("share_public_base_invalid")
        setBaseUrlError(errMsg)
        showToast(errMsg, "error")
      }
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : t("share_public_base_invalid")
      showToast(errMsg, "error")
    } finally {
      setSavingBaseUrl(false)
    }
  }

  const handleCopyUrl = async (url: string) => {
    if (!url) return
    const ok = await getCompanionApi().copyShareClipboard(url)
    if (ok) {
      setGeneratedLink((prev) => (prev && prev.url === url ? { ...prev, copied: true } : prev))
      showToast(t("share_copied_toast"), "success")
    } else {
      showToast(t("share_copy_failed_toast"), "warning")
    }
  }

  const handleCreateShare = async (e: React.FormEvent) => {
    e.preventDefault()
    if (creating || !target || !isCustomExpiryValid || !isCustomMaxSizeValid) return

    let expiresInHours: number | null = null
    if (expiryMode === "1h") expiresInHours = 1
    else if (expiryMode === "24h") expiresInHours = 24
    else if (expiryMode === "168h") expiresInHours = 168
    else if (expiryMode === "custom") expiresInHours = Number.parseInt(customHours.trim(), 10)

    setCreating(true)
    try {
      const api = getCompanionApi()
      const res = await api.createShare({
        path: target.canonical_rel,
        server_id: target.server_id,
        password: password.trim() ? password : null,
        expires_in_hours: expiresInHours,
        role: effectivePublicRole,
        max_upload_mb: effectiveMaxUploadMb,
        label: target.basename,
        copy_to_clipboard: true,
      })

      const url = res.share_url || res.share?.share_url || res.share?.resolved_url || ""
      if (!res.success || !url) {
        if (res.code === "SERVER_OFFLINE" || res.code === "BACKEND_OFFLINE") {
          setIsOnline(false)
        }
        showToast(mapShareErrorMessage(res.code, res.error, t), "error")
        return
      }

      setIsOnline(true)
      let copied = res.clipboard_copied === true
      if (!copied) {
        copied = await api.copyShareClipboard(url)
      }

      const token = res.share?.token || ""
      const isLanFallback = Boolean(res.is_lan_fallback ?? res.share?.is_lan_fallback)
      setGeneratedLink({ token, url, isLanFallback, copied })

      if (res.share) {
        setShares((prev) => [res.share!, ...prev.filter((s) => s.token !== res.share!.token)])
      }

      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current)
        copiedTimerRef.current = null
      }
      if (copied) {
        setJustCopied(true)
        copiedTimerRef.current = window.setTimeout(() => {
          setJustCopied(false)
          copiedTimerRef.current = null
        }, 2000)
        showToast(t("share_copied_toast"), "success")
      } else {
        setJustCopied(false)
        showToast(t("share_copy_failed_toast"), "warning")
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("share_err_offline"), "error")
    } finally {
      setCreating(false)
    }
  }

  const handleConfirmRevoke = async (token: string) => {
    if (revokingToken) return
    setRevokingToken(token)
    try {
      const res = await getCompanionApi().revokeShare(token, target?.server_id)
      if (!res.success && !res.already_revoked) {
        showToast(res.error || t("share_active_fetch_error"), "error")
        return
      }
      setShares((prev) => prev.filter((s) => s.token !== token))
      setGeneratedLink((prev) => (prev && prev.token === token ? null : prev))
      setRevokeConfirmToken(null)
      showToast(t("share_revoked_toast"), "success")
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("share_active_fetch_error"), "error")
    } finally {
      setRevokingToken(null)
    }
  }

  const internalRoleDisplay = useCallback(
    (role: InternalShareRole): string => {
      if (role === "administrator") return t("share_acct_role_admin")
      if (role === "editor") return t("share_role_editor")
      return t("share_role_viewer")
    },
    [t],
  )

  const handleGrantAccountShare = async (e: React.FormEvent) => {
    e.preventDefault()
    if (grantingAccount || !target || !selectedAccount) return
    setGrantingAccount(true)
    const targetUsername = selectedAccount
    const targetRole = effectiveAccountRole
    try {
      const res = await getCompanionApi().grantAccountShare({
        targetPath: target.canonical_rel,
        granteeUsername: targetUsername,
        role: targetRole,
        serverId: target.server_id,
      })
      if (!res.success || !res.share) {
        showToast(res.error || t("share_acct_fetch_error"), "error")
        return
      }
      setAccountShares((prev) => [res.share!, ...prev.filter((s) => s.id !== res.share!.id)])
      setSelectedAccount("")
      showToast(t("share_acct_granted_toast").replace("{username}", targetUsername), "success")
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("share_acct_fetch_error"), "error")
    } finally {
      setGrantingAccount(false)
    }
  }

  const handleUpdateAccountRole = async (row: AccountShareItem, nextRole: InternalShareRole) => {
    if (updatingGrantId !== null || removingGrantId !== null || row.role === nextRole) return
    setUpdatingGrantId(row.id)
    try {
      const res = await getCompanionApi().updateAccountShareRole(row.id, nextRole, target?.server_id)
      if (!res.success) {
        showToast(res.error || t("share_acct_fetch_error"), "error")
        return
      }
      const updated = res.share ?? { ...row, role: nextRole }
      setAccountShares((prev) => prev.map((item) => (item.id === row.id ? updated : item)))
      showToast(
        t("share_acct_updated_toast")
          .replace("{username}", row.grantee_username)
          .replace("{role}", internalRoleDisplay(updated.role)),
        "success",
      )
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("share_acct_fetch_error"), "error")
    } finally {
      setUpdatingGrantId(null)
    }
  }

  const handleConfirmRemoveAccount = async (row: AccountShareItem) => {
    if (removingGrantId !== null) return
    setRemovingGrantId(row.id)
    try {
      const res = await getCompanionApi().revokeAccountShare(row.id, target?.server_id)
      if (!res.success) {
        showToast(res.error || t("share_acct_fetch_error"), "error")
        return
      }
      setAccountShares((prev) => prev.filter((item) => item.id !== row.id))
      setRemoveConfirmGrantId(null)
      showToast(t("share_acct_removed_toast").replace("{username}", row.grantee_username), "success")
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("share_acct_fetch_error"), "error")
    } finally {
      setRemovingGrantId(null)
    }
  }

  const handleTabKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault()
      const next: ShareTab = activeTab === "public" ? "accounts" : "public"
      setActiveTab(next)
      if (next === "public") {
        publicTabBtnRef.current?.focus()
      } else {
        accountsTabBtnRef.current?.focus()
      }
    }
  }

  const activeItemShares = useMemo(() => {
    if (!target) return []
    const now = Date.now()
    return shares
      .filter(
        (s) =>
          !s.revoked &&
          (!s.expires_at || Date.parse(s.expires_at) > now) &&
          s.target_path === target.canonical_rel,
      )
      .sort((a, b) => {
        if (generatedLink && a.token === generatedLink.token) return -1
        if (generatedLink && b.token === generatedLink.token) return 1
        const ta = a.created_at ? Date.parse(a.created_at) : 0
        const tb = b.created_at ? Date.parse(b.created_at) : 0
        return tb - ta
      })
  }, [shares, target, generatedLink])

  const expiryOptions: Array<{ mode: ExpiryMode; label: string }> = [
    { mode: "unlimited", label: t("share_expiry_unlimited") },
    { mode: "1h", label: t("share_expiry_1h") },
    { mode: "24h", label: t("share_expiry_24h") },
    { mode: "168h", label: t("share_expiry_7d") },
    { mode: "custom", label: t("share_expiry_custom") },
  ]

  const maxSizeOptions: Array<{ mode: MaxUploadMbPreset; label: string }> = [
    { mode: "unlimited", label: t("share_max_size_unlimited") },
    { mode: "25", label: "25 MB" },
    { mode: "100", label: "100 MB" },
    { mode: "500", label: "500 MB" },
    { mode: "1024", label: "1 GB" },
    { mode: "custom", label: t("share_max_size_custom") },
  ]

  const serverDiskLabel = target
    ? target.is_local_only
      ? target.server_name || "Local"
      : `${target.server_name} · ${target.disk_name}`
    : ""

  const loadDeviceTargets = useCallback(async (activeTarget: ShareTargetInfo | null) => {
    setDeviceTargetsLoading(true)
    setDeviceTargetsOffline(false)
    setDeviceTargetsError(null)
    try {
      const api = getCompanionApi()
      if (typeof api.listDeviceTargets !== "function") {
        setOwnDevices([])
        setOtherAccounts([])
        setDeviceTargetsError(tRef.current("share_picker_offline"))
        return
      }
      const res = await api.listDeviceTargets(activeTarget?.server_id)
      if (res.success) {
        setOwnDevices(Array.isArray(res.own_devices) ? res.own_devices : [])
        setOtherAccounts(Array.isArray(res.other_accounts) ? res.other_accounts : [])
        setDeviceTargetsOffline(false)
        setDeviceTargetsError(null)
      } else {
        setOwnDevices([])
        setOtherAccounts([])
        setDeviceTargetsOffline(Boolean(res.offline))
        setDeviceTargetsError(res.error || tRef.current("share_picker_offline"))
      }
    } catch (err) {
      setOwnDevices([])
      setOtherAccounts([])
      setDeviceTargetsOffline(true)
      setDeviceTargetsError(err instanceof Error ? err.message : tRef.current("share_picker_offline"))
    } finally {
      setDeviceTargetsLoading(false)
    }
  }, [])

  const handleOpenDevicePicker = () => {
    if (!target || sendBusy || sendingDeviceKey) return
    setShowDevicePicker(true)
    void loadDeviceTargets(target)
  }

  const handlePickDeviceTarget = async (device: ShareDeviceTarget) => {
    if (!target || sendingDeviceKey) return
    const key = device.is_inbox ? "__mobile_inbox__" : `${device.owner_username || "own"}:${device.device_id}`
    const destName = device.is_inbox ? t("share_picker_inbox_title") : device.device_name || device.device_id
    setSendingDeviceKey(key)
    try {
      const api = getCompanionApi()
      if (typeof api.sendToDevice === "function") {
        const res = await api.sendToDevice({
          path: target.raw_path || target.canonical_rel,
          canonical_rel: target.is_local_only ? undefined : target.canonical_rel,
          is_dir: target.is_dir,
          is_local_only: target.is_local_only,
          target_device_id: device.is_inbox ? "" : device.device_id,
          target_device_name: destName,
          target_username: device.is_own_account === false ? device.owner_username : undefined,
          platform: device.is_inbox ? "android" : device.platform,
          is_inbox: Boolean(device.is_inbox),
          server_id: target.server_id,
        })
        if (res.success) {
          const msgKey = res.pending_approval
            ? "share_picker_sent_approval"
            : res.mode === "progress"
              ? "share_picker_sent_queued"
              : "share_picker_sent_ok"
          showToast(t(msgKey).replace("{device}", res.target_device_name || destName), "success")
          setShowDevicePicker(false)
        } else {
          showToast(res.error || t("share_active_fetch_error"), "error")
        }
      } else if (typeof api.sendToMobile === "function" && (device.is_inbox || device.platform !== "desktop")) {
        const res = await api.sendToMobile(target.raw_path || target.canonical_rel)
        if (res.success) {
          showToast(t("share_picker_sent_queued").replace("{device}", destName), "success")
          setShowDevicePicker(false)
        } else {
          showToast(res.error || t("share_active_fetch_error"), "error")
        }
      } else {
        showToast(t("share_active_fetch_error"), "error")
      }
    } finally {
      setSendingDeviceKey(null)
    }
  }

  const handleQuickCopyLink = async () => {
    if (!target || target.is_local_only || sendBusy) return
    const qPath = target.raw_path || target.canonical_rel
    if (!qPath) return
    setSendBusy("quick")
    try {
      const res = await getCompanionApi().quickSharePath(qPath)
      if (res.success || res.ok) {
        showToast(res.toast_title || t("share_copied_toast"), "success")
        void fetchShares(target)
      } else {
        showToast(res.toast_body || res.error || t("share_active_fetch_error"), "error")
      }
    } finally {
      setSendBusy(null)
    }
  }

  const handleCopyLocalViaMyServer = async () => {
    if (!target || sendBusy) return
    const cPath = target.raw_path || target.canonical_rel
    if (!cPath) return
    setSendBusy("copy")
    try {
      const api = getCompanionApi()
      if (typeof api.copyPathViaMyServer === "function") {
        const res = await api.copyPathViaMyServer(cPath)
        if (res.success) {
          showToast(t("share_copy_local_title"), "success")
        } else {
          showToast(res.error || t("share_active_fetch_error"), "error")
        }
      } else {
        showToast(t("share_active_fetch_error"), "error")
      }
    } finally {
      setSendBusy(null)
    }
  }

  return (
    <div
      className="wizard-win w-[400px] h-[560px] p-0 flex flex-col overflow-hidden rounded-[16px]"
      data-theme={theme}
      data-server-status={isOnline ? "online" : "offline"}
      data-testid="share-window"
      style={{
        width: 400,
        height: 560,
        padding: 0,
        backgroundImage: `url("${backdropFor(theme, !isOnline)}")`,
      }}
    >
      {/* Fixed Draggable Header */}
      <div
        className="wiz-header h-12 shrink-0 px-4 mb-0 border-b border-[var(--line)] flex items-center justify-between gap-2"
        style={{ marginBottom: 0 }}
        data-tauri-drag-region
        data-testid="share-drag-bar"
        onMouseDown={handleHeaderMouseDown}
      >
        <div className="flex items-center gap-2 min-w-0">
          <img
            src={theme === "light" ? assets.logoLightMark : assets.logoDarkMark}
            alt="MyServer"
            className="h-6 w-auto shrink-0 select-none"
            draggable={false}
          />
          <span className="bg-[var(--accent-soft)] border border-[var(--accent-border)] text-[var(--ink)] text-caption font-semibold px-2 py-1 rounded-full truncate">
            {t("share_win_title")}
          </span>
          <StatusDot tone={isOnline ? "success" : "danger"} />
        </div>
        <button
          type="button"
          className="wiz-icon-btn wiz-close size-8 shrink-0"
          style={{ width: 32, height: 32 }}
          aria-label={t("share_win_close_aria")}
          title={t("share_win_close_aria")}
          onClick={() => void getCompanionApi().closeShareWindow().catch(() => undefined)}
        >
          <X className="size-4" aria-hidden />
        </button>
      </div>

      {/* Floating In-Window Status Toast */}
      {toast ? (
        <div
          className={cx(
            "wiz-toast",
            toast.tone === "error" && "is-error",
            toast.tone === "success" && "is-success",
            toast.tone === "warning" && "is-warning",
          )}
          style={{ top: 54 }}
          role="status"
        >
          {toast.text}
        </div>
      ) : null}

      {/* Scrollable Body */}
      <div className="min-h-0 flex-1 overflow-y-auto scrollbar-slim p-4 space-y-4">
        {targetLoading && !target ? (
          <div className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-4 text-center text-body font-normal text-[var(--ink-muted)]">
            {t("share_win_loading")}
          </div>
        ) : !target ? (
          <div className="rounded-card border border-[var(--danger-border)] bg-[var(--danger-bg)] p-4 text-center text-body font-normal text-[var(--danger-ink)]">
            {targetError || t("share_win_no_target")}
          </div>
        ) : (
          <>
            {/* A. Target Item Header Card (E1) */}
            <div className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-4 flex items-center gap-4">
              <span className={target.is_dir ? "[&_svg]:text-warning" : "[&_svg]:text-[var(--ink-muted)]"}>
                <IconBadge icon={target.is_dir ? Folder : FileText} />
              </span>
              <div className="min-w-0 flex-1">
                <div
                  className="text-body font-semibold text-[var(--ink)] truncate"
                  title={target.basename}
                >
                  {target.basename}
                </div>
                <Mono
                  className="block truncate text-caption font-normal text-[var(--ink-subtle)]"
                  title={target.canonical_rel}
                >
                  {target.canonical_rel}
                </Mono>
              </div>
              <Chip size="sm" tone="neutral" className="max-w-[120px]">
                <span className="truncate" title={serverDiskLabel}>
                  {serverDiskLabel}
                </span>
              </Chip>
            </div>

            {/* Inline Any-to-Any Device Picker */}
            {showDevicePicker ? (
              <div
                data-testid="share-device-picker"
                className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-3.5 space-y-3"
              >
                <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--line)]">
                  <div className="flex items-center gap-2 min-w-0">
                    <button
                      type="button"
                      data-testid="share-picker-back"
                      onClick={() => setShowDevicePicker(false)}
                      className="inline-flex items-center justify-center size-7 rounded-control border border-[var(--line)] bg-[var(--surface-muted)] hover:bg-[var(--surface-hover)] text-[var(--ink)] cursor-pointer shrink-0"
                      aria-label={t("share_picker_back")}
                      title={t("share_picker_back")}
                    >
                      <ArrowLeft className="size-3.5" aria-hidden />
                    </button>
                    <span className="text-body font-semibold text-[var(--ink)] truncate">
                      {t("share_picker_title")}
                    </span>
                  </div>
                  <button
                    type="button"
                    data-testid="share-picker-refresh"
                    disabled={deviceTargetsLoading}
                    onClick={() => void loadDeviceTargets(target)}
                    className="inline-flex items-center justify-center size-7 rounded-control border border-[var(--line)] bg-[var(--surface-muted)] hover:bg-[var(--surface-hover)] disabled:opacity-50 text-[var(--ink-muted)] hover:text-[var(--ink)] cursor-pointer shrink-0"
                    aria-label={t("share_picker_refresh")}
                    title={t("share_picker_refresh")}
                  >
                    <RefreshCw className={cx("size-3.5", deviceTargetsLoading && "animate-spin")} aria-hidden />
                  </button>
                </div>

                {deviceTargetsLoading ? (
                  <div className="flex items-center justify-center gap-2 py-6 text-caption text-[var(--ink-muted)]">
                    <LoaderCircle className="size-4 animate-spin shrink-0" aria-hidden />
                    <span>{t("share_picker_loading")}</span>
                  </div>
                ) : (
                  <div className="space-y-3">
                    {deviceTargetsError ? (
                      <div
                        role="note"
                        className="rounded-control border border-[var(--warn-border)] bg-[var(--warn-bg)] px-2.5 py-2 text-caption text-[var(--warn-ink)]"
                      >
                        {deviceTargetsOffline ? t("share_picker_offline") : deviceTargetsError}
                      </div>
                    ) : null}

                    {/* My Devices (PC + Phones) */}
                    {ownDevices.length > 0 ? (
                      <div className="space-y-1.5">
                        <SectionLabel trailing={String(ownDevices.length)}>
                          {t("share_picker_my_devices")}
                        </SectionLabel>
                        <div className="space-y-1.5">
                          {ownDevices.map((dev) => {
                            const rowKey = `${dev.owner_username || "own"}:${dev.device_id}`
                            const isBusy = sendingDeviceKey === rowKey
                            const isDesktop = dev.platform === "desktop"
                            return (
                              <button
                                key={rowKey}
                                type="button"
                                data-testid={`share-target-${dev.device_id}`}
                                disabled={sendingDeviceKey !== null}
                                onClick={() => void handlePickDeviceTarget(dev)}
                                className="w-full rounded-tile border border-[var(--line)] bg-[var(--input-bg)] hover:bg-[var(--surface-hover)] disabled:opacity-60 px-3 py-2.5 flex items-center gap-2.5 text-left cursor-pointer transition-colors"
                              >
                                <span className="inline-flex size-8 items-center justify-center rounded-[10px] bg-[var(--accent-soft)] text-[var(--ink)] shrink-0">
                                  {isBusy ? (
                                    <LoaderCircle className="size-4 animate-spin" aria-hidden />
                                  ) : isDesktop ? (
                                    <Monitor className="size-4" aria-hidden />
                                  ) : (
                                    <Smartphone className="size-4" aria-hidden />
                                  )}
                                </span>
                                <span className="min-w-0 flex-1">
                                  <span className="block text-body font-semibold text-[var(--ink)] truncate">
                                    {dev.device_name}
                                  </span>
                                  <span className="block text-[11px] text-[var(--ink-subtle)] truncate">
                                    {isDesktop ? t("share_picker_badge_pc") : t("share_picker_badge_phone")}
                                  </span>
                                </span>
                                <Chip size="sm" tone={isDesktop ? "info" : "success"}>
                                  {isDesktop ? t("share_picker_badge_pc") : t("share_picker_badge_phone")}
                                </Chip>
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    ) : null}

                    {/* Other Accounts (grouped per account card with avatar, count & collapsible device list) */}
                    {otherAccounts.length > 0 ? (
                      <div className="space-y-1.5">
                        <SectionLabel trailing={String(otherAccounts.length)}>
                          {t("share_picker_other_accounts")}
                        </SectionLabel>
                        <div className="space-y-2">
                          {otherAccounts.map((grp) => {
                            const uname = grp.username
                            const isOpen = !collapsedOtherAccounts[uname]
                            const devCountLabel =
                              language === "id"
                                ? `${grp.devices.length} perangkat · ${t("share_picker_requires_approval")}`
                                : `${grp.devices.length} device${grp.devices.length === 1 ? "" : "s"} · ${t("share_picker_requires_approval")}`
                            return (
                              <div
                                key={uname}
                                data-testid={`share-account-group-${uname}`}
                                className="rounded-tile border border-[var(--line)] bg-[var(--input-bg)] overflow-hidden"
                              >
                                <button
                                  type="button"
                                  aria-expanded={isOpen}
                                  onClick={() =>
                                    setCollapsedOtherAccounts((prev) => ({ ...prev, [uname]: isOpen }))
                                  }
                                  className="w-full px-3 py-2 flex items-center justify-between gap-2 text-left hover:bg-[var(--surface-hover)] cursor-pointer transition-colors"
                                >
                                  <span className="flex items-center gap-2.5 min-w-0 flex-1">
                                    <span
                                      aria-hidden="true"
                                      className="inline-flex size-7 rounded-full bg-[var(--accent-soft)] border border-[var(--accent-border)] items-center justify-center text-caption font-bold text-[var(--ink)] shrink-0"
                                    >
                                      {uname.slice(0, 1).toUpperCase()}
                                    </span>
                                    <span className="min-w-0 flex-1">
                                      <span className="block text-body font-semibold text-[var(--ink)] truncate">
                                        {`@${uname}`}
                                      </span>
                                      <span className="block text-[11px] text-[var(--ink-subtle)] truncate">
                                        {devCountLabel}
                                      </span>
                                    </span>
                                  </span>
                                  <span className="inline-flex items-center gap-1.5 shrink-0">
                                    <span className="inline-flex items-center justify-center min-w-[20px] h-5 px-1.5 rounded-full bg-[var(--surface-muted)] text-[11px] font-semibold text-[var(--ink)] tabular-nums">
                                      {grp.devices.length}
                                    </span>
                                    <ChevronDown
                                      className={cx(
                                        "size-4 text-[var(--ink-muted)] transition-transform",
                                        isOpen && "rotate-180",
                                      )}
                                      aria-hidden
                                    />
                                  </span>
                                </button>
                                {isOpen ? (
                                  <div className="p-2 pt-2 border-t border-[var(--line)] space-y-1.5">
                                    {grp.devices.map((dev) => {
                                      const rowKey = `${dev.owner_username || uname}:${dev.device_id}`
                                      const isBusy = sendingDeviceKey === rowKey
                                      const isDesktop = dev.platform === "desktop"
                                      return (
                                        <button
                                          key={rowKey}
                                          type="button"
                                          data-testid={`share-target-cross-${dev.device_id}`}
                                          disabled={sendingDeviceKey !== null}
                                          onClick={() =>
                                            void handlePickDeviceTarget({
                                              ...dev,
                                              owner_username: uname,
                                              is_own_account: false,
                                            })
                                          }
                                          className="w-full rounded-control border border-[var(--line)] bg-[var(--surface-elevated)] hover:bg-[var(--surface-hover)] disabled:opacity-60 px-2.5 py-2 flex items-center gap-2.5 text-left cursor-pointer transition-colors"
                                        >
                                          <span className="relative inline-flex size-7 items-center justify-center rounded-[9px] bg-[var(--surface-muted)] text-[var(--ink)] shrink-0">
                                            {isBusy ? (
                                              <LoaderCircle className="size-3.5 animate-spin" aria-hidden />
                                            ) : isDesktop ? (
                                              <Monitor className="size-3.5" aria-hidden />
                                            ) : (
                                              <Smartphone className="size-3.5" aria-hidden />
                                            )}
                                          </span>
                                          <span className="min-w-0 flex-1">
                                            <span className="block text-caption font-semibold text-[var(--ink)] truncate">
                                              {dev.device_name}
                                            </span>
                                          </span>
                                          <Chip size="sm" tone="warning">
                                            {isDesktop ? t("share_picker_badge_pc") : t("share_picker_badge_phone")}
                                          </Chip>
                                        </button>
                                      )
                                    })}
                                  </div>
                                ) : null}
                              </div>
                            )
                          })}
                        </div>
                      </div>
                    ) : null}

                    {ownDevices.length === 0 && otherAccounts.length === 0 && !deviceTargetsError ? (
                      <p className="text-caption text-[var(--ink-muted)] px-1">
                        {t("share_picker_empty")}
                      </p>
                    ) : null}

                    {/* Always-available Mobile Inbox fallback */}
                    <div className="pt-1 border-t border-[var(--line)]">
                      <button
                        type="button"
                        data-testid="share-target-mobile-inbox"
                        disabled={sendingDeviceKey !== null}
                        onClick={() =>
                          void handlePickDeviceTarget({
                            device_id: "__mobile_inbox__",
                            device_name: t("share_picker_inbox_title"),
                            platform: "android",
                            is_own_account: true,
                            is_inbox: true,
                          })
                        }
                        className="w-full rounded-tile border border-[var(--accent-border)] bg-[var(--accent-soft)] hover:brightness-95 disabled:opacity-60 px-3 py-2.5 flex items-center gap-2.5 text-left cursor-pointer transition-colors"
                      >
                        <span className="inline-flex size-8 items-center justify-center rounded-[10px] bg-[var(--surface-elevated)] text-[var(--ink)] shrink-0">
                          {sendingDeviceKey === "__mobile_inbox__" ? (
                            <LoaderCircle className="size-4 animate-spin" aria-hidden />
                          ) : (
                            <Inbox className="size-4" aria-hidden />
                          )}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block text-body font-semibold text-[var(--ink)] truncate">
                            {t("share_picker_inbox_title")}
                          </span>
                          <span className="block text-[11px] text-[var(--ink-muted)] truncate">
                            {t("share_picker_inbox_sub")}
                          </span>
                        </span>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ) : (
            <>
            {/* Unified Send File Actions (aligned with Android Share sheet) */}
            <div className="space-y-2">
              <SectionLabel>{t("share_send_file_section")}</SectionLabel>
              <div className="grid grid-cols-2 gap-2.5">
                <button
                  type="button"
                  data-testid="share-btn-send-device"
                  disabled={sendBusy !== null || sendingDeviceKey !== null}
                  onClick={handleOpenDevicePicker}
                  className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] hover:bg-[var(--surface-hover)] disabled:opacity-60 p-3 flex flex-col items-start gap-2 text-left cursor-pointer transition-colors min-w-0"
                >
                  <span className="inline-flex size-8 items-center justify-center rounded-[10px] bg-[var(--accent-soft)] text-[var(--ink)] shrink-0">
                    <Smartphone className="size-4" aria-hidden />
                  </span>
                  <span className="min-w-0 w-full">
                    <span className="block text-caption font-semibold text-[var(--ink)] truncate">
                      {t("share_send_device_title")}
                    </span>
                    <span className="block text-[11px] leading-tight text-[var(--ink-muted)] line-clamp-2">
                      {t("share_send_device_sub")}
                    </span>
                  </span>
                </button>
                {target.is_local_only ? (
                  <button
                    type="button"
                    data-testid="share-btn-copy-local"
                    disabled={sendBusy !== null}
                    onClick={() => void handleCopyLocalViaMyServer()}
                    className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] hover:bg-[var(--surface-hover)] disabled:opacity-60 p-3 flex flex-col items-start gap-2 text-left cursor-pointer transition-colors min-w-0"
                  >
                    <span className="inline-flex size-8 items-center justify-center rounded-[10px] bg-[var(--surface-muted)] text-[var(--ink)] shrink-0">
                      {sendBusy === "copy" ? (
                        <LoaderCircle className="size-4 animate-spin" aria-hidden />
                      ) : (
                        <Copy className="size-4" aria-hidden />
                      )}
                    </span>
                    <span className="min-w-0 w-full">
                      <span className="block text-caption font-semibold text-[var(--ink)] truncate">
                        {t("share_copy_local_title")}
                      </span>
                      <span className="block text-[11px] leading-tight text-[var(--ink-muted)] line-clamp-2">
                        {t("share_copy_local_sub")}
                      </span>
                    </span>
                  </button>
                ) : (
                  <button
                    type="button"
                    data-testid="share-btn-quick-copy"
                    disabled={sendBusy !== null}
                    onClick={() => void handleQuickCopyLink()}
                    className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] hover:bg-[var(--surface-hover)] disabled:opacity-60 p-3 flex flex-col items-start gap-2 text-left cursor-pointer transition-colors min-w-0"
                  >
                    <span className="inline-flex size-8 items-center justify-center rounded-[10px] bg-[var(--surface-muted)] text-[var(--ink)] shrink-0">
                      {sendBusy === "quick" ? (
                        <LoaderCircle className="size-4 animate-spin" aria-hidden />
                      ) : (
                        <Zap className="size-4" aria-hidden />
                      )}
                    </span>
                    <span className="min-w-0 w-full">
                      <span className="block text-caption font-semibold text-[var(--ink)] truncate">
                        {t("share_quick_link_title")}
                      </span>
                      <span className="block text-[11px] leading-tight text-[var(--ink-muted)] line-clamp-2">
                        {t("share_quick_link_sub")}
                      </span>
                    </span>
                  </button>
                )}
              </div>
            </div>

            {target.is_local_only ? (
              <div
                data-testid="share-local-only-notice"
                className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] p-3.5 text-caption text-[var(--ink-muted)] flex items-start gap-2.5"
              >
                <AlertTriangle className="size-4 shrink-0 mt-0.5 text-warning" aria-hidden />
                <div className="min-w-0 space-y-1">
                  <p className="font-medium text-[var(--ink)]">{t("share_local_only_hint")}</p>
                  {target.resolve_error_code && target.resolve_error_code !== "LOCAL_DRIVE" ? (
                    <p className="text-[11px] text-[var(--ink-subtle)] break-words">
                      {target.resolve_error_message || target.resolve_error_code}
                    </p>
                  ) : null}
                </div>
              </div>
            ) : (
              <>
            {/* E7 Dual-Tab Switcher: Public Link | Backend Accounts */}
            <div
              role="tablist"
              aria-label={t("share_win_title")}
              onKeyDown={handleTabKeyDown}
              className="grid grid-cols-2 gap-1 p-1 rounded-[10px] border border-[var(--line)] bg-[var(--seg-track)]"
            >
              <button
                ref={publicTabBtnRef}
                id={publicTabId}
                type="button"
                role="tab"
                aria-selected={activeTab === "public"}
                aria-controls={publicPanelId}
                tabIndex={activeTab === "public" ? 0 : -1}
                onClick={() => setActiveTab("public")}
                className={
                  activeTab === "public"
                    ? "inline-flex items-center justify-center gap-1.5 rounded-control border border-[var(--seg-active-border)] bg-[var(--seg-active)] text-[var(--seg-active-ink)] px-2 py-2 text-caption font-semibold shadow-xs cursor-pointer truncate"
                    : "inline-flex items-center justify-center gap-1.5 rounded-control border border-transparent bg-transparent text-[var(--ink-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--ink)] px-2 py-2 text-caption font-normal cursor-pointer truncate"
                }
              >
                <Link2 className="size-4 shrink-0" aria-hidden />
                <span className="truncate">{t("share_tab_public")}</span>
              </button>
              <button
                ref={accountsTabBtnRef}
                id={accountsTabId}
                type="button"
                role="tab"
                aria-selected={activeTab === "accounts"}
                aria-controls={accountsPanelId}
                tabIndex={activeTab === "accounts" ? 0 : -1}
                onClick={() => setActiveTab("accounts")}
                className={
                  activeTab === "accounts"
                    ? "inline-flex items-center justify-center gap-1.5 rounded-control border border-[var(--seg-active-border)] bg-[var(--seg-active)] text-[var(--seg-active-ink)] px-2 py-2 text-caption font-semibold shadow-xs cursor-pointer truncate"
                    : "inline-flex items-center justify-center gap-1.5 rounded-control border border-transparent bg-transparent text-[var(--ink-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--ink)] px-2 py-2 text-caption font-normal cursor-pointer truncate"
                }
              >
                <Users className="size-4 shrink-0" aria-hidden />
                <span className="truncate">{t("share_tab_accounts")}</span>
                {accountShares.length > 0 ? (
                  <span
                    data-testid="accounts-tab-count"
                    className="inline-flex items-center justify-center min-w-[18px] h-[18px] px-1 rounded-full bg-[var(--accent-soft)] border border-[var(--accent-border)] text-[var(--ink)] text-[10px] font-semibold tabular-nums"
                  >
                    {accountShares.length}
                  </span>
                ) : null}
              </button>
            </div>

            {activeTab === "public" ? (
              <div
                id={publicPanelId}
                role="tabpanel"
                aria-labelledby={publicTabId}
                className="space-y-4"
              >
            {/* B. Share Configuration Card (E2 / E7) */}
            <form
              onSubmit={handleCreateShare}
              className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-4 space-y-4"
            >
              {/* Link Role Selector (Viewer default | Editor) */}
              <div className="space-y-2">
                <span className="block text-caption font-semibold text-[var(--ink)]">
                  {t("share_role_label")}
                </span>
                <div
                  role="radiogroup"
                  aria-label={t("share_role_label")}
                  className="grid grid-cols-2 gap-1 p-1 rounded-tile border border-[var(--line)] bg-[var(--seg-track)]"
                >
                  {(["viewer", "editor"] as const).map((roleOption) => {
                    const selected = effectivePublicRole === roleOption
                    const isEditorDisabled = roleOption === "editor" && !target.is_dir
                    return (
                      <button
                        key={roleOption}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        aria-disabled={isEditorDisabled ? "true" : undefined}
                        disabled={isEditorDisabled}
                        onClick={() => {
                          if (!isEditorDisabled) setPublicRole(roleOption)
                        }}
                        className={
                          selected
                            ? "rounded-control border border-[var(--seg-active-border)] bg-[var(--seg-active)] text-[var(--seg-active-ink)] px-2 py-2 text-caption font-semibold shadow-xs cursor-pointer truncate"
                            : "rounded-control border border-transparent bg-transparent text-[var(--ink-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--ink)] disabled:opacity-45 disabled:cursor-not-allowed px-2 py-2 text-caption font-normal cursor-pointer truncate"
                        }
                      >
                        {roleOption === "editor" ? t("share_role_editor") : t("share_role_viewer")}
                      </button>
                    )
                  })}
                </div>
                <p className="text-caption font-normal text-[var(--ink-subtle)]">
                  {!target.is_dir
                    ? t("share_role_single_file_note")
                    : effectivePublicRole === "editor"
                      ? t("share_role_editor_hint")
                      : t("share_role_viewer_hint")}
                </p>

                {effectivePublicRole === "editor" && password.trim() === "" ? (
                  <div
                    role="note"
                    data-testid="editor-nopwd-warning"
                    className="rounded-control border border-[var(--warn-border)] bg-[var(--warn-bg)] px-3 py-2 text-caption font-normal text-[var(--warn-ink)] flex items-start gap-2"
                  >
                    <AlertTriangle className="size-4 shrink-0 mt-0.5" aria-hidden />
                    <span>{t("share_editor_nopwd_warn")}</span>
                  </div>
                ) : null}
              </div>

              {/* Max File Size Selector (visible ONLY when role === "editor") */}
              {effectivePublicRole === "editor" ? (
                <div className="space-y-2">
                  <span className="block text-caption font-semibold text-[var(--ink)]">
                    {t("share_max_size_label")}
                  </span>
                  <div
                    role="radiogroup"
                    aria-label={t("share_max_size_label")}
                    className="grid grid-cols-3 gap-1 p-1 rounded-tile border border-[var(--line)] bg-[var(--seg-track)]"
                  >
                    {maxSizeOptions.map((opt) => {
                      const selected = maxSizeMode === opt.mode
                      return (
                        <button
                          key={opt.mode}
                          type="button"
                          role="radio"
                          aria-checked={selected}
                          onClick={() => setMaxSizeMode(opt.mode)}
                          className={
                            selected
                              ? "rounded-control border border-[var(--seg-active-border)] bg-[var(--seg-active)] text-[var(--seg-active-ink)] px-2 py-2 text-caption font-semibold shadow-xs cursor-pointer truncate"
                              : "rounded-control border border-transparent bg-transparent text-[var(--ink-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--ink)] px-2 py-2 text-caption font-normal cursor-pointer truncate"
                          }
                        >
                          {opt.label}
                        </button>
                      )
                    })}
                  </div>

                  {maxSizeMode === "custom" ? (
                    <div className="space-y-1">
                      <div className="flex items-center gap-2">
                        <input
                          type="number"
                          min={1}
                          max={102400}
                          step={1}
                          aria-label={t("share_max_size_custom")}
                          value={customMaxMb}
                          onChange={(e) => setCustomMaxMb(e.target.value)}
                          className="w-28 rounded-control border border-[var(--input-border)] bg-[var(--input-bg)] px-2 py-2 text-body font-normal text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--input-focus)]"
                        />
                        <span className="text-caption font-normal text-[var(--ink-subtle)]">
                          {t("share_max_size_unit")}
                        </span>
                      </div>
                      {!isCustomMaxSizeValid ? (
                        <p role="alert" className="text-caption font-normal text-[var(--danger-ink)]">
                          {t("share_max_size_invalid")}
                        </p>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}
              {/* Optional Password */}
              <div className="space-y-2">
                <label
                  htmlFor={passwordId}
                  className="block text-caption font-semibold text-[var(--ink)]"
                >
                  {t("share_password_label")}
                </label>
                <div className="relative flex items-center min-w-0">
                  <input
                    id={passwordId}
                    type={showPassword ? "text" : "password"}
                    autoComplete="new-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder={t("share_password_placeholder")}
                    className="min-w-0 flex-1 rounded-control border border-[var(--input-border)] bg-[var(--input-bg)] py-2 pl-2 pr-8 text-body font-normal text-[var(--ink)] placeholder:text-[var(--ink-subtle)] outline-none focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--input-focus)]"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((prev) => !prev)}
                    aria-label={showPassword ? t("share_password_hide_aria") : t("share_password_show_aria")}
                    title={showPassword ? t("share_password_hide_aria") : t("share_password_show_aria")}
                    className="absolute right-0 top-0 inline-flex size-8 items-center justify-center text-[var(--ink-muted)] hover:text-[var(--ink)] cursor-pointer"
                  >
                    {showPassword ? <EyeOff className="size-4" aria-hidden /> : <Eye className="size-4" aria-hidden />}
                  </button>
                </div>
              </div>

              {/* Expiration Segmented Control */}
              <div className="space-y-2">
                <span className="block text-caption font-semibold text-[var(--ink)]">
                  {t("share_expiry_label")}
                </span>
                <div
                  role="radiogroup"
                  aria-label={t("share_expiry_label")}
                  className="grid grid-cols-5 gap-1 p-1 rounded-tile border border-[var(--line)] bg-[var(--seg-track)]"
                >
                  {expiryOptions.map((opt) => {
                    const selected = expiryMode === opt.mode
                    return (
                      <button
                        key={opt.mode}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        onClick={() => setExpiryMode(opt.mode)}
                        className={
                          selected
                            ? "rounded-control border border-[var(--seg-active-border)] bg-[var(--seg-active)] text-[var(--seg-active-ink)] px-2 py-2 text-caption font-semibold shadow-xs cursor-pointer truncate"
                            : "rounded-control border border-transparent bg-transparent text-[var(--ink-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--ink)] px-2 py-2 text-caption font-normal cursor-pointer truncate"
                        }
                      >
                        {opt.label}
                      </button>
                    )
                  })}
                </div>

                {expiryMode === "custom" ? (
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <input
                        type="number"
                        min={1}
                        max={8760}
                        step={1}
                        aria-label={t("share_expiry_custom")}
                        value={customHours}
                        onChange={(e) => setCustomHours(e.target.value)}
                        className="w-24 rounded-control border border-[var(--input-border)] bg-[var(--input-bg)] px-2 py-2 text-body font-normal text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--input-focus)]"
                      />
                      <span className="text-caption font-normal text-[var(--ink-subtle)]">
                        {t("share_expiry_custom_unit")}
                      </span>
                    </div>
                    {!isCustomExpiryValid ? (
                      <p role="alert" className="text-caption font-normal text-[var(--danger-ink)]">
                        {t("share_expiry_invalid")}
                      </p>
                    ) : null}
                  </div>
                ) : null}
              </div>

              {/* STRICT SECH-03 Admin-Only Public Base URL (omitted from DOM when loading or non-admin) */}
              {isAdmin === true ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <label
                      htmlFor={baseUrlId}
                      className="text-caption font-semibold text-[var(--ink)]"
                    >
                      {t("share_public_base_label")}
                    </label>
                    <Chip size="sm" tone="info">
                      {t("share_public_base_admin_chip")}
                    </Chip>
                  </div>
                  <div className="flex items-center gap-2 min-w-0">
                    <input
                      id={baseUrlId}
                      type="url"
                      aria-label={t("share_public_base_label")}
                      placeholder={t("share_public_base_placeholder")}
                      value={publicBaseUrl}
                      onChange={(e) => {
                        setPublicBaseUrl(e.target.value)
                        if (baseUrlError) setBaseUrlError(null)
                      }}
                      className="min-w-0 flex-1 rounded-control border border-[var(--input-border)] bg-[var(--input-bg)] px-2 py-2 text-body font-normal text-[var(--ink)] placeholder:text-[var(--ink-subtle)] outline-none focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--input-focus)]"
                    />
                    <button
                      type="button"
                      disabled={savingBaseUrl}
                      aria-busy={savingBaseUrl || undefined}
                      onClick={() => void handleSaveBaseUrl()}
                      className="shrink-0 inline-flex items-center gap-1 rounded-control border border-[var(--btn-sec-border)] bg-[var(--btn-sec-bg)] text-[var(--btn-sec-ink)] hover:bg-[var(--btn-sec-hover-bg)] hover:border-[var(--btn-sec-hover-border)] disabled:opacity-50 px-2 py-2 text-caption font-semibold cursor-pointer"
                    >
                      {savingBaseUrl ? <LoaderCircle className="size-3.5 animate-spin" aria-hidden /> : null}
                      {t("share_public_base_save")}
                    </button>
                  </div>
                  {baseUrlError ? (
                    <p role="alert" className="text-caption font-normal text-[var(--danger-ink)]">
                      {baseUrlError}
                    </p>
                  ) : null}
                  <p className="text-caption font-normal text-[var(--ink-subtle)]">
                    {t("share_public_base_help")}
                  </p>
                </div>
              ) : null}

              {/* Primary CTA */}
              <button
                type="submit"
                disabled={creating || !target || !isCustomExpiryValid || !isCustomMaxSizeValid}
                aria-busy={creating || undefined}
                className="w-full inline-flex items-center justify-center gap-2 rounded-control px-4 py-2 text-body font-semibold border border-[var(--btn-primary-border)] bg-[image:var(--btn-primary-bg)] text-[var(--btn-primary-ink)] shadow-[var(--btn-primary-shadow)] hover:brightness-105 active:translate-y-px disabled:bg-[var(--btn-primary-disabled-bg)] disabled:bg-none disabled:border-[var(--btn-primary-disabled-border)] disabled:text-[var(--btn-primary-disabled-ink)] disabled:shadow-none cursor-pointer"
              >
                {creating ? (
                  <>
                    <LoaderCircle className="size-4 animate-spin shrink-0" aria-hidden />
                    <span>{t("share_cta_creating")}</span>
                  </>
                ) : justCopied ? (
                  <>
                    <Check className="size-4 shrink-0" aria-hidden />
                    <span>{t("share_cta_copied")}</span>
                  </>
                ) : (
                  <>
                    <Link2 className="size-4 shrink-0" aria-hidden />
                    <span>{t("share_cta_create")}</span>
                  </>
                )}
              </button>
            </form>

            {/* C. Generated Share Link Result Card (E3) */}
            {generatedLink ? (
              <div
                data-testid="generated-share-card"
                className="rounded-card border border-[var(--ok-border)] bg-[var(--surface-elevated)] backdrop-blur-xs p-4 space-y-4"
              >
                <SectionLabel
                  trailing={
                    generatedLink.copied ? (
                      <span className="inline-flex items-center gap-1 rounded-full border border-[var(--ok-border)] bg-[var(--ok-bg)] text-[var(--ok-ink)] px-2 py-1 text-caption font-semibold">
                        <Check className="size-4" aria-hidden />
                        {t("share_copied_badge")}
                      </span>
                    ) : undefined
                  }
                >
                  {t("share_generated_section")}
                </SectionLabel>

                <div className="rounded-control border border-[var(--input-border)] bg-[var(--input-bg)] px-2 py-2 flex items-center justify-between gap-2 min-w-0">
                  <Mono
                    className="truncate text-caption font-normal text-[var(--ink)] select-all"
                    title={generatedLink.url}
                  >
                    {generatedLink.url}
                  </Mono>
                </div>

                {generatedLink.isLanFallback ? (
                  <div
                    role="note"
                    className="rounded-control border border-[var(--warn-border)] bg-[var(--warn-bg)] px-2 py-2 text-caption font-normal text-[var(--warn-ink)]"
                  >
                    {isAdmin === true ? t("share_lan_warn_admin") : t("share_lan_warn_non_admin")}
                  </div>
                ) : null}

                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => void handleCopyUrl(generatedLink.url)}
                    className="inline-flex items-center justify-center gap-1.5 rounded-control border border-[var(--btn-sec-border)] bg-[var(--btn-sec-bg)] text-[var(--btn-sec-ink)] hover:bg-[var(--btn-sec-hover-bg)] hover:border-[var(--btn-sec-hover-border)] px-2 py-2 text-caption font-semibold cursor-pointer"
                  >
                    <Copy className="size-4 shrink-0" aria-hidden />
                    <span className="truncate">{t("share_btn_copy_link")}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => void getCompanionApi().openExternalBrowser(generatedLink.url)}
                    className="inline-flex items-center justify-center gap-1.5 rounded-control border border-[var(--btn-sec-border)] bg-[var(--btn-sec-bg)] text-[var(--btn-sec-ink)] hover:bg-[var(--btn-sec-hover-bg)] hover:border-[var(--btn-sec-hover-border)] px-2 py-2 text-caption font-semibold cursor-pointer"
                  >
                    <ExternalLink className="size-4 shrink-0 text-info" aria-hidden />
                    <span className="truncate">{t("share_btn_open_browser")}</span>
                  </button>
                </div>

                <div className="flex items-center gap-4 rounded-tile border border-[var(--line)] bg-[var(--input-bg)] p-2">
                  <QrCodeSvg
                    url={generatedLink.url}
                    ariaLabel={t("share_qr_aria")}
                    fallbackText={t("share_qr_fallback")}
                  />
                  <p className="text-caption font-normal text-[var(--ink-subtle)]">
                    {t("share_qr_guidance")}
                  </p>
                </div>
              </div>
            ) : null}

            {/* D. Active Links for This Item (E4) */}
            <div className="space-y-2">
              <SectionLabel trailing={String(activeItemShares.length)}>
                {t("share_active_section")}
              </SectionLabel>

              {sharesLoading ? (
                <div data-testid="active-links-skeleton" className="space-y-2">
                  <div className="h-16 rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] animate-pulse" />
                  <div className="h-16 rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] animate-pulse" />
                </div>
              ) : sharesError ? (
                <div className="rounded-tile border border-[var(--danger-border)] bg-[var(--danger-bg)] p-3 flex items-center justify-between gap-2">
                  <span className="text-caption font-normal text-[var(--danger-ink)]">
                    {sharesError}
                  </span>
                  <TextAction tone="neutral" onClick={() => void fetchShares(target)}>
                    {t("share_btn_refresh_links")}
                  </TextAction>
                </div>
              ) : activeItemShares.length === 0 ? (
                <div className="rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-6 text-center space-y-2">
                  <p className="text-body font-semibold text-[var(--ink)]">
                    {t("share_active_empty_title")}
                  </p>
                  <p className="text-caption font-normal text-[var(--ink-subtle)]">
                    {t("share_active_empty_body")}
                  </p>
                </div>
              ) : (
                <div className="space-y-2">
                  {activeItemShares.map((share) => {
                    const count = share.download_count ?? 0
                    const downloadsLabel =
                      count === 1
                        ? t("share_downloads_singular")
                        : t("share_downloads_plural").replace("{count}", String(count))
                    const shareUrl = share.resolved_url || share.share_url
                    const isConfirming = revokeConfirmToken === share.token
                    const isRevoking = revokingToken === share.token
                    const shareRole: PublicShareRole = share.role === "editor" ? "editor" : "viewer"
                    const shareMaxMb =
                      share.max_upload_mb ??
                      (typeof share.max_upload_bytes === "number" && share.max_upload_bytes > 0
                        ? Math.round(share.max_upload_bytes / (1024 * 1024))
                        : null)

                    return (
                      <div
                        key={share.token}
                        data-testid={`active-share-row-${share.token}`}
                        className="rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-2 space-y-2"
                      >
                        <div className="flex flex-wrap items-center gap-2 min-w-0">
                          <Mono
                            className="truncate max-w-full text-caption font-semibold text-[var(--ink)]"
                            title={`/s/${share.token}`}
                          >
                            {`/s/${share.token}`}
                          </Mono>
                          <Chip size="sm" tone={shareRole === "editor" ? "success" : "neutral"}>
                            {shareRole === "editor" ? t("share_role_editor") : t("share_role_viewer")}
                          </Chip>
                          {shareRole === "editor" && shareMaxMb !== null ? (
                            <Chip size="sm" tone="neutral">
                              {t("share_max_size_chip").replace("{mb}", String(shareMaxMb))}
                            </Chip>
                          ) : null}
                          <Chip size="sm" tone="neutral">
                            <span title={share.expires_at || undefined}>
                              {share.expires_at
                                ? formatExpiryLabel(share.expires_at, language)
                                : t("share_expiry_unlimited")}
                            </span>
                          </Chip>
                          {share.password_protected ? (
                            <Chip size="sm" tone="info" icon={Lock}>
                              {t("share_chip_password")}
                            </Chip>
                          ) : null}
                          <span className="text-caption font-normal text-[var(--ink-subtle)]">
                            {downloadsLabel}
                          </span>
                        </div>

                        {isConfirming ? (
                          <div className="rounded-control border border-[var(--danger-border)] bg-[var(--danger-bg)] p-2 flex items-center justify-between gap-2">
                            <span className="text-caption font-semibold text-[var(--danger-ink)]">
                              {t("share_revoke_confirm_prompt")}
                            </span>
                            <div className="flex items-center gap-2 shrink-0">
                              <TextAction
                                tone="neutral"
                                disabled={isRevoking}
                                onClick={() => setRevokeConfirmToken(null)}
                              >
                                {t("share_btn_keep_link")}
                              </TextAction>
                              <Button
                                size="sm"
                                variant="danger"
                                state={isRevoking ? "busy" : "idle"}
                                disabled={isRevoking}
                                onClick={() => void handleConfirmRevoke(share.token)}
                              >
                                {t("share_btn_revoke_link")}
                              </Button>
                            </div>
                          </div>
                        ) : (
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              aria-label={t("share_btn_copy_aria")}
                              onClick={() => void handleCopyUrl(shareUrl)}
                              className="inline-flex items-center gap-1 rounded-control border border-[var(--btn-sec-border)] bg-[var(--btn-sec-bg)] text-[var(--btn-sec-ink)] hover:bg-[var(--btn-sec-hover-bg)] hover:border-[var(--btn-sec-hover-border)] px-2 py-1 text-caption font-semibold cursor-pointer"
                            >
                              <Copy className="size-4 shrink-0" aria-hidden />
                              <span>{t("share_btn_copy")}</span>
                            </button>
                            <button
                              type="button"
                              aria-label={t("share_btn_open_aria")}
                              onClick={() => void getCompanionApi().openExternalBrowser(shareUrl)}
                              className="inline-flex items-center gap-1 rounded-control border border-[var(--btn-subtle-border)] bg-[var(--btn-subtle-bg)] text-[var(--btn-subtle-ink)] hover:bg-[var(--surface-hover)] px-2 py-1 text-caption font-semibold cursor-pointer"
                            >
                              <ExternalLink className="size-4 shrink-0 text-info" aria-hidden />
                              <span>{t("share_btn_open")}</span>
                            </button>
                            <button
                              type="button"
                              aria-label={t("share_btn_revoke_aria")}
                              onClick={() => setRevokeConfirmToken(share.token)}
                              className="inline-flex items-center gap-1 rounded-control px-2 py-1 text-caption font-semibold text-[var(--danger-ink)] hover:bg-[var(--danger-bg)] cursor-pointer"
                            >
                              <Trash2 className="size-4 shrink-0" aria-hidden />
                              <span>{t("share_btn_revoke")}</span>
                            </button>
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
              </div>
            ) : (
              <div
                id={accountsPanelId}
                role="tabpanel"
                aria-labelledby={accountsTabId}
                className="space-y-4"
              >
                {/* Grant Access Form Card */}
                <form
                  onSubmit={handleGrantAccountShare}
                  className="rounded-card border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-4 space-y-4"
                >
                  <div className="space-y-2">
                    <label
                      htmlFor={accountSelectId}
                      className="block text-caption font-semibold text-[var(--ink)]"
                    >
                      {t("share_acct_picker_label")}
                    </label>
                    {!accountsLoading &&
                    !accountsError &&
                    accountCandidates.length > 0 &&
                    availableCandidates.length === 0 ? (
                      <p className="text-caption font-normal text-[var(--ink-subtle)]">
                        {t("share_acct_all_granted")}
                      </p>
                    ) : (
                      <select
                        id={accountSelectId}
                        value={selectedAccount}
                        onChange={(e) => setSelectedAccount(e.target.value)}
                        disabled={grantingAccount || accountsLoading || availableCandidates.length === 0}
                        className="w-full rounded-control border border-[var(--input-border)] bg-[var(--input-bg)] px-2 py-2 text-body font-normal text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--input-focus)] disabled:opacity-50"
                      >
                        <option value="">{t("share_acct_picker_placeholder")}</option>
                        {availableCandidates.map((cand) => (
                          <option key={cand.id} value={cand.username}>
                            {cand.username}
                          </option>
                        ))}
                      </select>
                    )}
                  </div>

                  {/* Account Role Selector (Viewer | Editor | Admin) */}
                  <div className="space-y-2">
                    <span className="block text-caption font-semibold text-[var(--ink)]">
                      {t("share_acct_role_label")}
                    </span>
                    <div
                      role="radiogroup"
                      aria-label={t("share_acct_role_label")}
                      className="grid grid-cols-3 gap-1 p-1 rounded-tile border border-[var(--line)] bg-[var(--seg-track)]"
                    >
                      {(
                        [
                          { role: "viewer" as const, label: t("share_role_viewer"), disabled: false },
                          { role: "editor" as const, label: t("share_role_editor"), disabled: !target.is_dir },
                          {
                            role: "administrator" as const,
                            label: t("share_acct_role_admin"),
                            disabled: !canGrantAdmin,
                            title: t("share_acct_role_admin_tip"),
                          },
                        ] as Array<{
                          role: InternalShareRole
                          label: string
                          disabled: boolean
                          title?: string
                        }>
                      ).map((opt) => {
                        const selected = effectiveAccountRole === opt.role
                        return (
                          <button
                            key={opt.role}
                            type="button"
                            role="radio"
                            aria-checked={selected}
                            aria-disabled={opt.disabled ? "true" : undefined}
                            disabled={opt.disabled}
                            title={opt.title}
                            onClick={() => {
                              if (!opt.disabled) setAccountRole(opt.role)
                            }}
                            className={
                              selected
                                ? "rounded-control border border-[var(--seg-active-border)] bg-[var(--seg-active)] text-[var(--seg-active-ink)] px-2 py-2 text-caption font-semibold shadow-xs cursor-pointer truncate"
                                : "rounded-control border border-transparent bg-transparent text-[var(--ink-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--ink)] disabled:opacity-45 disabled:cursor-not-allowed px-2 py-2 text-caption font-normal cursor-pointer truncate"
                            }
                          >
                            {opt.label}
                          </button>
                        )
                      })}
                    </div>
                    <p className="text-caption font-normal text-[var(--ink-subtle)]">
                      {!target.is_dir
                        ? t("share_role_single_file_note")
                        : effectiveAccountRole === "administrator"
                          ? t("share_acct_scope_admin")
                          : effectiveAccountRole === "editor"
                            ? t("share_acct_scope_editor")
                            : t("share_acct_scope_viewer")}
                    </p>
                  </div>

                  {/* Primary CTA */}
                  <button
                    type="submit"
                    disabled={grantingAccount || !selectedAccount || accountsLoading}
                    aria-busy={grantingAccount || undefined}
                    className="w-full inline-flex items-center justify-center gap-2 rounded-control px-4 py-2 text-body font-semibold border border-[var(--btn-primary-border)] bg-[image:var(--btn-primary-bg)] text-[var(--btn-primary-ink)] shadow-[var(--btn-primary-shadow)] hover:brightness-105 active:translate-y-px disabled:bg-[var(--btn-primary-disabled-bg)] disabled:bg-none disabled:border-[var(--btn-primary-disabled-border)] disabled:text-[var(--btn-primary-disabled-ink)] disabled:shadow-none cursor-pointer"
                  >
                    {grantingAccount ? (
                      <>
                        <LoaderCircle className="size-4 animate-spin shrink-0" aria-hidden />
                        <span>{t("share_acct_grant_busy")}</span>
                      </>
                    ) : (
                      <>
                        <UserPlus className="size-4 shrink-0" aria-hidden />
                        <span>{t("share_acct_grant_cta")}</span>
                      </>
                    )}
                  </button>
                </form>

                {/* Shared Accounts List */}
                <div className="space-y-2">
                  <SectionLabel trailing={String(accountShares.length)}>
                    {t("share_acct_section")}
                  </SectionLabel>

                  {accountsLoading ? (
                    <div data-testid="account-shares-skeleton" className="space-y-2">
                      <div className="h-14 rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] animate-pulse" />
                      <div className="h-14 rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] animate-pulse" />
                    </div>
                  ) : accountsError ? (
                    <div className="rounded-tile border border-[var(--danger-border)] bg-[var(--danger-bg)] p-3 flex items-center justify-between gap-2">
                      <span className="text-caption font-normal text-[var(--danger-ink)]">
                        {accountsError}
                      </span>
                      <TextAction tone="neutral" onClick={() => void fetchAccountData(target)}>
                        {t("share_acct_btn_refresh")}
                      </TextAction>
                    </div>
                  ) : accountShares.length === 0 ? (
                    <div className="rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-6 text-center space-y-2">
                      <p className="text-body font-semibold text-[var(--ink)]">
                        {t("share_acct_empty_title")}
                      </p>
                      <p className="text-caption font-normal text-[var(--ink-subtle)]">
                        {t("share_acct_empty_body")}
                      </p>
                    </div>
                  ) : (
                    <div className="space-y-2">
                      {accountShares.map((row) => {
                        const isConfirming = removeConfirmGrantId === row.id
                        const isUpdating = updatingGrantId === row.id
                        const isRemoving = removingGrantId === row.id
                        return (
                          <div
                            key={row.id}
                            data-testid={`account-share-row-${row.id}`}
                            className="rounded-tile border border-[var(--line)] bg-[var(--surface-elevated)] backdrop-blur-xs p-2 space-y-2"
                          >
                            <div className="flex items-center justify-between gap-2 min-w-0">
                              <div className="flex items-center gap-2 min-w-0 flex-1">
                                <span
                                  aria-hidden="true"
                                  className="size-7 rounded-full border border-[var(--line)] bg-[var(--seg-track)] flex items-center justify-center text-caption font-semibold text-[var(--ink)] shrink-0"
                                >
                                  {row.grantee_username.slice(0, 1).toUpperCase()}
                                </span>
                                <span
                                  className="min-w-0 truncate text-body font-semibold text-[var(--ink)]"
                                  title={row.grantee_username}
                                >
                                  {row.grantee_username}
                                </span>
                              </div>

                              {!isConfirming ? (
                                <div className="flex items-center gap-2 shrink-0">
                                  <select
                                    aria-label={`${t("share_acct_role_label")} ${row.grantee_username}`}
                                    value={row.role}
                                    disabled={isUpdating || isRemoving}
                                    onChange={(e) =>
                                      void handleUpdateAccountRole(row, e.target.value as InternalShareRole)
                                    }
                                    className="rounded-control border border-[var(--input-border)] bg-[var(--input-bg)] px-2 py-1 text-caption font-semibold text-[var(--ink)] outline-none focus:border-[var(--accent)] disabled:opacity-50 cursor-pointer"
                                  >
                                    <option value="viewer">{t("share_role_viewer")}</option>
                                    <option value="editor" disabled={!target.is_dir}>
                                      {t("share_role_editor")}
                                    </option>
                                    <option value="administrator" disabled={!canGrantAdmin}>
                                      {t("share_acct_role_admin")}
                                    </option>
                                  </select>
                                  <button
                                    type="button"
                                    disabled={isUpdating || isRemoving}
                                    aria-label={`${t("share_acct_btn_remove")} ${row.grantee_username}`}
                                    onClick={() => setRemoveConfirmGrantId(row.id)}
                                    className="inline-flex items-center gap-1 rounded-control px-2 py-1 text-caption font-semibold text-[var(--danger-ink)] hover:bg-[var(--danger-bg)] disabled:opacity-50 cursor-pointer"
                                  >
                                    <Trash2 className="size-3.5 shrink-0" aria-hidden />
                                    <span>{t("share_acct_btn_remove")}</span>
                                  </button>
                                </div>
                              ) : null}
                            </div>

                            {isConfirming ? (
                              <div className="rounded-control border border-[var(--danger-border)] bg-[var(--danger-bg)] p-2 flex items-center justify-between gap-2">
                                <span className="text-caption font-semibold text-[var(--danger-ink)] truncate">
                                  {t("share_acct_remove_prompt").replace("{username}", row.grantee_username)}
                                </span>
                                <div className="flex items-center gap-2 shrink-0">
                                  <TextAction
                                    tone="neutral"
                                    disabled={isRemoving}
                                    onClick={() => setRemoveConfirmGrantId(null)}
                                  >
                                    {t("share_acct_btn_keep")}
                                  </TextAction>
                                  <Button
                                    size="sm"
                                    variant="danger"
                                    state={isRemoving ? "busy" : "idle"}
                                    disabled={isRemoving}
                                    onClick={() => void handleConfirmRemoveAccount(row)}
                                  >
                                    {t("share_acct_btn_remove")}
                                  </Button>
                                </div>
                              </div>
                            ) : null}
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>
              </div>
            )}
              </>
            )}
            </>
            )}
          </>
        )}
      </div>
    </div>
  )
}

export default ShareWindow
