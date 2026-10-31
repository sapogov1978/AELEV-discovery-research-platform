/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_CRAWLER_API_URL?: string;
  readonly VITE_ZONE_API_URL?: string;
}

interface ImportMetaEnv {
  readonly VITE_KEYCLOAK_URL?: string;
  readonly VITE_KEYCLOAK_REALM?: string;
  readonly VITE_KEYCLOAK_CLIENT_ID?: string;
  readonly VITE_PLATFORM_UI_ORIGIN?: string;
  readonly VITE_API_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
