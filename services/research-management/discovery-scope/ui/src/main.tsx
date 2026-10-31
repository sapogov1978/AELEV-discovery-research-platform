import React from "react";
import ReactDOM from "react-dom/client";
import "./styles.css";
import "@aelev/operator-ui-kit/presentation.css";
import { App } from "./App";
import { startPlatformBridge } from "./platformBridge";

startPlatformBridge();
ReactDOM.createRoot(document.getElementById("root")!).render(<React.StrictMode><App /></React.StrictMode>);
