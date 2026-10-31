import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  envPrefix: "AELEV_ASC_",
  publicDir: "node_modules/@aelev/operator-ui-kit/public",
});
