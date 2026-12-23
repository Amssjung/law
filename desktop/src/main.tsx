import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { isTauri } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { Comparison } from "./Comparison";
import "./index.css";

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  isTauri() && getCurrentWindow().label === "comparison" ? <Comparison /> : <React.StrictMode>
    <App />
  </React.StrictMode>,
);
