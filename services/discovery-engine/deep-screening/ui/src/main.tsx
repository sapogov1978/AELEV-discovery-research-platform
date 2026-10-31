import React from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";
import { startPlatformBridge } from "./platformBridge";
import "./styles.css";
import "@aelev/operator-ui-kit/presentation.css";

startPlatformBridge();
ReactDOM.createRoot(document.getElementById("root")!).render(<React.StrictMode><App /></React.StrictMode>);
