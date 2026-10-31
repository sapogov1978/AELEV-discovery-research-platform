import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("Platform UI bridge", () => {
  it("replays READY after a slower stylesheet handshake", async () => {
    const messages: Array<Record<string, unknown>> = [];
    const listeners = new Map<string, (event: MessageEvent) => void>();
    const parent = { postMessage: (message: Record<string, unknown>) => messages.push(message) } as unknown as Window;
    const link = { dataset: {}, rel: "", href: "", integrity: "", crossOrigin: "", onload: () => {}, onerror: () => {} };
    vi.stubGlobal("window", {
      parent,
      btoa: (value: string) => value,
      addEventListener: (name: string, listener: (event: MessageEvent) => void) => listeners.set(name, listener),
      removeEventListener: (name: string) => listeners.delete(name),
    });
    vi.stubGlobal("document", {
      documentElement: { lang: "ru" },
      createElement: () => link,
      head: { append: () => link.onload() },
    });
    vi.stubEnv("VITE_AELEV_DSC_PLATFORM_UI_ORIGIN", "https://shell.invalid");
    vi.resetModules();
    const { reportRefresh, startPlatformBridge } = await import("./platformBridge");

    expect(startPlatformBridge()).toBe(true);
    reportRefresh("READY", "2026-10-28T22:39:57.051Z");
    expect(messages).toEqual([{ type: "AELEV_UI_READY", version: 1 }]);
    listeners.get("message")?.({
      data: {
        type: "AELEV_UI_CONTEXT",
        version: 1,
        language: "ru",
        stylesheet_url: "https://shell.invalid/presentation/v6.css",
        stylesheet_sha256: "16b5dbb04ce93570ca83750d71a14406624be4bd9c840cdd98a7c0e876e33496",
      },
      origin: "https://shell.invalid",
      source: parent,
    } as MessageEvent);
    await Promise.resolve();

    expect(messages.at(-1)).toEqual({
      type: "AELEV_UI_REFRESH",
      version: 1,
      sequence: 1,
      phase: "READY",
      poll_seconds: 3600,
      updated_at: "2026-10-28T22:39:57.051Z",
    });
  });
});
