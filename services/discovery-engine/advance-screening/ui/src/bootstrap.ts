import { loadSettings } from "./runtimeSettings";

void loadSettings().then(() => import("./main")).catch(() => {
  const root = document.getElementById("root");
  if (root) {
    root.textContent = "Не удалось загрузить конфигурацию приложения. Проверьте состояние установки.";
    root.setAttribute("role", "alert");
  }
});
