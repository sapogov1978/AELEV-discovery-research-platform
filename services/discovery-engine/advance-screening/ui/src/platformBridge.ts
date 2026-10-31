import { PLATFORM_PRESENTATION_PATH, PLATFORM_PRESENTATION_SHA256 } from "@aelev/operator-ui-kit/presentation";

type RefreshPhase = "LOADING" | "READY" | "ERROR";
export type PlatformLanguage = "ru" | "en";

type PlatformContext = {
  type: "AELEV_UI_CONTEXT";
  version: 1;
  language: PlatformLanguage;
  stylesheet_url: string;
  stylesheet_sha256: string;
};

const runtimeOrigin = typeof window === "undefined" ? undefined : window.aelevAdvanceSettings?.platform_ui_origin;
const configuredOrigin = runtimeOrigin ?? import.meta.env.AELEV_ASC_PLATFORM_UI_ORIGIN as string | undefined;
const shellOrigin = configuredOrigin ? new URL(configuredOrigin).origin : "";
const stylesheetUrl = shellOrigin + PLATFORM_PRESENTATION_PATH;
const stylesheetSha256 = PLATFORM_PRESENTATION_SHA256;
const contextKeys = "language,stylesheet_sha256,stylesheet_url,type,version";
export const REFRESH_POLL_SECONDS = 60;
export const embedded = typeof window !== "undefined" && window.parent !== window;
let connected = false;
let sequence = 0;
let phase: RefreshPhase = "LOADING";
let updatedAt: string | null = null;
let stylesheetPromise: Promise<void> | undefined;
let platformLanguage: PlatformLanguage = typeof document !== "undefined" && document.documentElement.lang === "en" ? "en" : "ru";
const languageListeners = new Set<() => void>();

export function getPlatformLanguage(): PlatformLanguage {
  return platformLanguage;
}

export function subscribePlatformLanguage(listener: () => void): () => void {
  languageListeners.add(listener);
  return () => languageListeners.delete(listener);
}

export function setPlatformLanguage(language: PlatformLanguage): void {
  document.documentElement.lang = language;
  if (platformLanguage === language) return;
  platformLanguage = language;
  languageListeners.forEach(listener => listener());
}

function sriDigest(hex: string): string {
  const bytes = hex.match(/.{2}/g)?.map(value => String.fromCharCode(Number.parseInt(value, 16))).join("") ?? "";
  return "sha256-" + window.btoa(bytes);
}

function installStylesheet(): Promise<void> {
  if (stylesheetPromise) return stylesheetPromise;
  stylesheetPromise = new Promise((resolve, reject) => {
    const link = document.createElement("link");
    link.dataset.aelevPlatform = "v3";
    link.rel = "stylesheet";
    link.href = stylesheetUrl;
    link.integrity = sriDigest(stylesheetSha256);
    link.crossOrigin = "anonymous";
    link.onload = () => resolve();
    link.onerror = () => reject(new Error("platform stylesheet integrity check failed"));
    document.head.append(link);
  });
  return stylesheetPromise;
}

export function isPlatformContext(
  event: Pick<MessageEvent, "data" | "origin" | "source">,
  parentWindow: Window,
): event is MessageEvent<PlatformContext> {
  const value = event.data as Record<string, unknown> | null;
  return event.origin === shellOrigin
    && event.source === parentWindow
    && value !== null
    && typeof value === "object"
    && Object.keys(value).sort().join() === contextKeys
    && value.type === "AELEV_UI_CONTEXT"
    && value.version === 1
    && (value.language === "ru" || value.language === "en")
    && value.stylesheet_url === stylesheetUrl
    && value.stylesheet_sha256 === stylesheetSha256;
}

export function reportRefresh(nextPhase: RefreshPhase, nextUpdatedAt: string | null = null): void {
  phase = nextPhase;
  updatedAt = nextPhase === "READY" ? nextUpdatedAt : updatedAt;
  if (!connected || !embedded || !shellOrigin) return;
  window.parent.postMessage({
    type: "AELEV_UI_REFRESH",
    version: 1,
    sequence: ++sequence,
    phase,
    poll_seconds: REFRESH_POLL_SECONDS,
    updated_at: phase === "READY" ? updatedAt : null,
  }, shellOrigin);
}

export function startPlatformBridge(): boolean {
  if (!embedded || !shellOrigin || new URL(shellOrigin).protocol !== "https:") return embedded;
  const listener = (event: MessageEvent) => {
    if (!isPlatformContext(event, window.parent)) return;
    setPlatformLanguage(event.data.language);
    void installStylesheet().then(() => {
      connected = true;
      reportRefresh(phase, updatedAt);
    }).catch(() => {
      connected = true;
      reportRefresh("ERROR");
    });
  };
  window.addEventListener("message", listener);
  window.addEventListener("pagehide", () => {
    connected = false;
    window.removeEventListener("message", listener);
  }, { once: true });
  window.parent.postMessage({ type: "AELEV_UI_READY", version: 1 }, shellOrigin);
  return true;
}
