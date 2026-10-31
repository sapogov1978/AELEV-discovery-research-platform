export type RuntimeSettings = {
  owner: "advance-screening";
  schema_version: 1;
  keycloak_url: string;
  keycloak_realm: string;
  keycloak_client_id: string;
  platform_ui_origin: string;
};

declare global {
  interface Window {
    aelevAdvanceSettings?: Readonly<RuntimeSettings>;
  }
}

function address(value: unknown, originOnly: boolean): value is string {
  if (typeof value !== "string" || value.length > 2048 || /[\s\\"'<>;{}]/.test(value)) return false;
  try {
    const url = new URL(value);
    const local = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
    return !url.username && !url.password && !url.search && !url.hash
      && (url.protocol === "https:" || (local && url.protocol === "http:"))
      && (!originOnly || value === url.origin);
  } catch {
    return false;
  }
}

export function validateSettings(value: unknown): Readonly<RuntimeSettings> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error("ASC_UI_CONFIG_INVALID");
  const settings = value as Record<string, unknown>;
  if (Object.keys(settings).sort().join() !== "keycloak_client_id,keycloak_realm,keycloak_url,owner,platform_ui_origin,schema_version"
    || settings.owner !== "advance-screening" || settings.schema_version !== 1
    || !address(settings.keycloak_url, false) || !address(settings.platform_ui_origin, true)
    || typeof settings.keycloak_realm !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(settings.keycloak_realm)
    || typeof settings.keycloak_client_id !== "string" || !/^[A-Za-z0-9_.-]{1,128}$/.test(settings.keycloak_client_id)) {
    throw new Error("ASC_UI_CONFIG_INVALID");
  }
  return Object.freeze({ ...settings }) as Readonly<RuntimeSettings>;
}

export async function loadSettings(): Promise<void> {
  const response = await fetch("/runtime-config.json", { cache: "no-store", credentials: "same-origin", redirect: "error" });
  // Existing installations retain their build-time settings. Managed installs
  // provide the complete file; malformed or unavailable configuration fails closed.
  if (response.status === 404) return;
  if (!response.ok || Number(response.headers.get("content-length") ?? 0) > 8192) throw new Error("ASC_UI_CONFIG_UNAVAILABLE");
  const raw = await response.text();
  if (raw.length > 8192) throw new Error("ASC_UI_CONFIG_INVALID");
  window.aelevAdvanceSettings = validateSettings(JSON.parse(raw));
}
