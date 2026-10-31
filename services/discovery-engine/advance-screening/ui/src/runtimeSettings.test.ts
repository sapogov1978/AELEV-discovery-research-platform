import { afterEach, describe, expect, it, vi } from "vitest";
import { loadSettings, validateSettings } from "./runtimeSettings";

const config = {
  owner: "advance-screening",
  schema_version: 1,
  keycloak_url: "https://identity.example/auth",
  keycloak_realm: "aelev",
  keycloak_client_id: "advance-screening-ui",
  platform_ui_origin: "https://platform.example",
};

afterEach(() => vi.unstubAllGlobals());

describe("installation-specific UI settings", () => {
  it("accepts only the complete public contract and freezes it", () => {
    expect(validateSettings(config)).toEqual(config);
    expect(Object.isFrozen(validateSettings(config))).toBe(true);
    expect(() => validateSettings({ ...config, password: "not-allowed" })).toThrow();
    expect(() => validateSettings({ ...config, owner: "another-owner" })).toThrow();
  });

  it.each([
    { keycloak_url: "http://identity.example" },
    { keycloak_url: "https://user@identity.example" },
    { keycloak_url: "https://identity.example/#fragment" },
    { platform_ui_origin: "https://platform.example/path" },
    { keycloak_realm: "../../other" },
    { keycloak_client_id: "" },
  ])("refuses an unsafe configuration %s", fields => {
    expect(() => validateSettings({ ...config, ...fields })).toThrow();
  });

  it("loads before application initialization without caching or redirects", async () => {
    const target = {};
    vi.stubGlobal("window", target);
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(config)));
    vi.stubGlobal("fetch", fetcher);
    await loadSettings();
    expect(target).toEqual({ aelevAdvanceSettings: config });
    expect(fetcher).toHaveBeenCalledWith("/runtime-config.json", { cache: "no-store", credentials: "same-origin", redirect: "error" });
  });

  it("preserves legacy build settings only for a missing managed file", async () => {
    vi.stubGlobal("window", {});
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 404 })));
    await loadSettings();
    expect(window.aelevAdvanceSettings).toBeUndefined();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 503 })));
    await expect(loadSettings()).rejects.toThrow("ASC_UI_CONFIG_UNAVAILABLE");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>not a config</html>")));
    await expect(loadSettings()).rejects.toThrow();
  });
});
