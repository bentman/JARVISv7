import { test } from "node:test";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { strict as assert } from "node:assert";
import { createApiClient } from "../src/api-client.js";
import { restartScopeDisables } from "../src/components/settings-panel.js";
import { main, apiClient, settingsPanel, modelsPanel, actionsPanel, extensionsPanel, agentsPanel, backend, lib, index, style, cargoToml, tauriConfig, desktopSource } from "./support.mjs";

test("operator panels must render through DOM text APIs and the api client only", async () => {
  for (const [panel, source] of Object.entries({ agentsPanel, actionsPanel, extensionsPanel, modelsPanel })) {
    for (const banned of ["innerHTML", "fetch(", "localStorage", "style.display"]) {
      assert.ok(!source.includes(banned), `${panel} must not use ${banned}`);
    }
  }
});

test("desktop shell files the harness does not load must exist", async () => {
  for (const relativePath of [
    "../package.json",
    "../src-tauri/build.rs",
    "../src-tauri/src/main.rs",
    "../src-tauri/icons/icon.png",
    "../src-tauri/icons/icon.ico",
  ]) {
    assert.ok(existsSync(new URL(relativePath, import.meta.url)), `required desktop file missing: ${relativePath}`);
  }
});

test("Tauri must enable tray-icon support and launch the backend daemon", async () => {
  assert.deepEqual(tauriConfig.bundle.icon, ["icons/icon.png", "icons/icon.ico"]);
  assert.ok(cargoToml.includes("tray-icon"), "Tauri must enable tray-icon support");
  assert.ok(lib.includes("TrayIconBuilder"), "Tauri shell must build the tray icon");
  assert.ok(backend.includes("run_backend.py"), "desktop must launch the backend entrypoint");
  assert.ok(!`${backend}\n${lib}`.includes("run_jarvis.py"), "desktop must not launch the diagnostic script");
  assert.ok(backend.includes("/daemon/status"), "desktop must probe daemon status before spawning");
  assert.ok(backend.includes("/daemon/shutdown"), "desktop daemon stop must use the token-protected backend route");
});

test("desktop voice must stay backend-owned and restart scopes stay isolated", async () => {
  assert.ok(!main.includes("getUserMedia"), "desktop PTT must not capture WebView microphone audio");
  assert.ok(!main.includes("MediaRecorder"), "desktop PTT must not record WebView microphone audio");
  assert.ok(backend.includes("/session/ptt"), "backend bridge must call resident /session/ptt");
  assert.ok(!backend.includes("application/octet-stream"), "desktop voice must not use raw upload bytes");
  assert.ok(!backend.toLowerCase().includes("multipart"), "voice upload must not use multipart");
  assert.ok(!main.toLowerCase().includes("websocket"), "desktop must not use WebSockets");
  assert.ok(!backend.includes("Client::new()"), "backend requests must reuse the shared HTTP client");
  assert.ok(!settingsPanel.includes("http://127.0.0.1:8765/config/operator"), "settings panel must not call backend URL directly");
  assert.ok(!settingsPanel.includes("models-panel.js"), "Models must not be nested inside the operator settings form");
  assert.equal(restartScopeDisables(["operator"], "operator"), true);
  assert.equal(restartScopeDisables(["operator"], "model"), false, "restart scopes must not leak across categories");
  assert.equal(restartScopeDisables(new Set(["model"]), "model"), true);
  assert.equal(restartScopeDisables(null, "operator"), false);
});

test("every client command must be a registered Tauri command and every bridge call a backend route", async () => {
  const invoked = new Set([...apiClient.matchAll(/invoke(?:Api)?\((?:invoke, )?"([a-z_]+)"/g)].map((m) => m[1]));
  const handlerStart = lib.indexOf("generate_handler![");
  const handlers = lib.slice(handlerStart, lib.indexOf("]", handlerStart));
  const registered = new Set([...handlers.matchAll(/([a-z_]+)\s*[,\n]/g)].map((m) => m[1]));
  assert.deepEqual([...invoked].filter((command) => !registered.has(command)), [], "the client must not invoke an unregistered command");
  assert.deepEqual([...registered].filter((command) => !invoked.has(command)), [], "every registered command must be used by the client");

  const normalize = (path) => path.split("?")[0].replace(/\{[^}]*\}/g, "{}").replace(/\/$/, "") || "/";
  const called = new Set([...backend.matchAll(/format!\(\s*"\{base_url\}(\/[^"]*)"/g)].map((m) => normalize(m[1])));
  for (const m of `${backend}\n${lib}`.matchAll(/\b(?:get_json|post_wake_action)\([^;]*?"(\/[^"]*)"/g)) called.add(normalize(m[1]));
  const routesDir = new URL("../../backend/app/api/routes/", import.meta.url);
  const routes = [];
  for (const file of readdirSync(routesDir).filter((name) => name.endsWith(".py"))) {
    const text = readFileSync(new URL(file, routesDir), "utf8");
    const prefix = text.match(/APIRouter\(prefix="([^"]*)"/)?.[1] ?? "";
    for (const m of text.matchAll(/@router\.(?:get|post|put|delete|patch)\(\s*"([^"]*)"/g)) routes.push(normalize(prefix + m[1]).split("/"));
  }
  // A trailing placeholder in a bridge path selects one of several backend actions (e.g. /extensions/{id}/{action}).
  const served = (path) => routes.some((route) => route.length === path.length
    && path.every((segment, i) => segment === route[i] || (segment === "{}" && i === path.length - 1)));
  assert.ok(called.size > 40, "the bridge route scan must find the bridge's backend calls");
  assert.deepEqual([...called].filter((path) => !served(path.split("/"))), [], "every bridge call must reach a backend route");
});

test("backend startup failures must reach the operator with their diagnostics", async () => {
  const structured = { failure: "backend exited", diagnostics: { python_path: "py", port: "8765" } };
  const failing = (message) => createApiClient(async () => { throw new Error(message); });

  const fromPayload = await failing(JSON.stringify(structured)).startBackend().catch((error) => error);
  assert.equal(fromPayload.message, "backend exited");
  assert.deepEqual(fromPayload.diagnostics, structured);

  const fromText = await failing("backend exited\npython=C:\\py\\python.exe\nscript=run_backend.py\nport=8765").startBackend().catch((error) => error);
  assert.equal(fromText.message, "backend exited");
  assert.deepEqual(fromText.diagnostics.diagnostics, {
    python_path: "C:\\py\\python.exe", backend_script_path: "run_backend.py", port: "8765",
  });
});
