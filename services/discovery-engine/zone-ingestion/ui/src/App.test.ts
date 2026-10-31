import { describe, expect, it } from "vitest";

import appSource from "./App.tsx?raw";

describe("zone-ingestion page heading", () => {
  it("delegates the heading and subtitle structure to Platform UI", () => {
    expect(appSource).toContain('import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage"');
    expect(appSource).toContain("return <PlatformPage");
    expect(appSource).toContain("title={state ?");
    expect(appSource).toContain("description={state ?");
  });
});
