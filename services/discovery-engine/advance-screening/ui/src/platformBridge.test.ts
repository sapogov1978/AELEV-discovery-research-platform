import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("platform UI bridge contract", () => {
  it("uses the installed origin instead of an old build-time address", async () => {
    const parent = {} as Window;
    vi.stubGlobal("window", { parent, aelevAdvanceSettings: { platform_ui_origin: "https://installed.example" } });
    vi.stubGlobal("document", { documentElement: { lang: "ru" } });
    vi.stubEnv("AELEV_ASC_PLATFORM_UI_ORIGIN", "https://old-build.example");
    vi.resetModules();
    const { isPlatformContext } = await import("./platformBridge");
    const context = {
      type: "AELEV_UI_CONTEXT", version: 1, language: "ru",
      stylesheet_url: "https://installed.example/presentation/v6.css",
      stylesheet_sha256: "16b5dbb04ce93570ca83750d71a14406624be4bd9c840cdd98a7c0e876e33496",
    };
    expect(isPlatformContext({ data: context, origin: "https://installed.example", source: parent }, parent)).toBe(true);
    expect(isPlatformContext({ data: context, origin: "https://old-build.example", source: parent }, parent)).toBe(false);
  });

  it("recognizes the iframe without obsolete query parameters", async () => {
    const parent = {} as Window;
    vi.stubGlobal("window", { parent, btoa: (value: string) => value });
    vi.stubGlobal("document", { documentElement: { lang: "ru" } });
    vi.stubEnv("AELEV_ASC_PLATFORM_UI_ORIGIN", "https://shell.invalid");
    vi.resetModules();
    const { embedded } = await import("./platformBridge");
    expect(embedded).toBe(true);
  });

  it("pins the exact shell origin and context fields", async () => {
    const parent = {} as Window;
    vi.stubGlobal("window", { parent, btoa: (value: string) => value });
    vi.stubGlobal("document", { documentElement: { lang: "ru" } });
    vi.stubEnv("AELEV_ASC_PLATFORM_UI_ORIGIN", "https://shell.invalid");
    vi.resetModules();
    const { isPlatformContext } = await import("./platformBridge");
    const context = {
      type: "AELEV_UI_CONTEXT",
      version: 1,
      language: "ru",
      stylesheet_url: "https://shell.invalid/presentation/v6.css",
      stylesheet_sha256: "16b5dbb04ce93570ca83750d71a14406624be4bd9c840cdd98a7c0e876e33496",
    };
    expect(isPlatformContext({ data: context, origin: "https://shell.invalid", source: parent }, parent)).toBe(true);
    expect(isPlatformContext({ data: { ...context, token: "forbidden" }, origin: "https://shell.invalid", source: parent }, parent)).toBe(false);
    expect(isPlatformContext({ data: context, origin: "https://attacker.invalid", source: parent }, parent)).toBe(false);
  });

  it("loads pinned SRI before reporting the first embedded refresh", async () => {
    const messages: Array<Record<string, unknown>> = [];
    const listeners = new Map<string, (event: MessageEvent) => void>();
    const parent = { postMessage: (message: Record<string, unknown>) => messages.push(message) } as unknown as Window;
    const windowMock = {
      parent,
      btoa: (value: string) => value,
      addEventListener: (name: string, listener: (event: MessageEvent) => void) => listeners.set(name, listener),
      removeEventListener: (name: string) => listeners.delete(name),
    };
    const link = { dataset: {}, rel: "", href: "", integrity: "", crossOrigin: "", onload: () => {}, onerror: () => {} };
    vi.stubGlobal("window", windowMock);
    vi.stubGlobal("document", {
      documentElement: { lang: "ru" },
      createElement: () => link,
      head: { append: () => link.onload() },
    });
    vi.stubEnv("AELEV_ASC_PLATFORM_UI_ORIGIN", "https://shell.invalid");
    vi.resetModules();
    const { getPlatformLanguage, reportRefresh, startPlatformBridge } = await import("./platformBridge");
    expect(startPlatformBridge()).toBe(true);
    expect(messages).toEqual([{ type: "AELEV_UI_READY", version: 1 }]);
    reportRefresh("READY", "2026-10-14T20:00:00.000Z");
    expect(messages).toHaveLength(1);
    listeners.get("message")?.({ data: {
      type: "AELEV_UI_CONTEXT",
      version: 1,
      language: "en",
      stylesheet_url: "https://shell.invalid/presentation/v6.css",
      stylesheet_sha256: "16b5dbb04ce93570ca83750d71a14406624be4bd9c840cdd98a7c0e876e33496",
    }, origin: "https://shell.invalid", source: parent } as MessageEvent);
    await Promise.resolve();
    expect(getPlatformLanguage()).toBe("en");
    expect(link.href).toBe("https://shell.invalid/presentation/v6.css");
    expect(link.integrity.startsWith("sha256-")).toBe(true);
    expect(messages.at(-1)).toEqual({
      type: "AELEV_UI_REFRESH",
      version: 1,
      sequence: 1,
      phase: "READY",
      poll_seconds: 60,
      updated_at: "2026-10-14T20:00:00.000Z",
    });
  });

  it("applies a valid language context even when the stylesheet cannot load", async () => {
    const listeners = new Map<string, (event: MessageEvent) => void>();
    const parent = { postMessage: () => undefined } as unknown as Window;
    const windowMock = {
      parent,
      btoa: (value: string) => value,
      addEventListener: (name: string, listener: (event: MessageEvent) => void) => listeners.set(name, listener),
      removeEventListener: (name: string) => listeners.delete(name),
    };
    const link = { dataset: {}, rel: "", href: "", integrity: "", crossOrigin: "", onload: () => {}, onerror: () => {} };
    vi.stubGlobal("window", windowMock);
    vi.stubGlobal("document", {
      documentElement: { lang: "ru" },
      createElement: () => link,
      head: { append: () => link.onerror() },
    });
    vi.stubEnv("AELEV_ASC_PLATFORM_UI_ORIGIN", "https://shell.invalid");
    vi.resetModules();
    const { getPlatformLanguage, startPlatformBridge } = await import("./platformBridge");
    startPlatformBridge();
    listeners.get("message")?.({ data: {
      type: "AELEV_UI_CONTEXT",
      version: 1,
      language: "en",
      stylesheet_url: "https://shell.invalid/presentation/v6.css",
      stylesheet_sha256: "16b5dbb04ce93570ca83750d71a14406624be4bd9c840cdd98a7c0e876e33496",
    }, origin: "https://shell.invalid", source: parent } as MessageEvent);
    await Promise.resolve();
    expect(getPlatformLanguage()).toBe("en");
    expect(document.documentElement.lang).toBe("en");
  });
});
