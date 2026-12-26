const { app, BrowserWindow, Menu, dialog, shell } = require("electron");
const { spawn } = require("child_process");
const fs = require("fs");
const http = require("http");
const path = require("path");

const API_BASE = "http://127.0.0.1:8000";
const MAX_PDF_BYTES = 12 * 1024 * 1024;

let mainWindow = null;
let spawnedBackend = null;

function resolveBackendDir() {
  const candidates = [
    process.env.ACTIONLENS_BACKEND_DIR,
    path.resolve(__dirname, "..", "backend"),
    "/home/rgukt/Desktop/actionlens/backend",
  ].filter(Boolean);
  return candidates.find((dir) => fs.existsSync(path.join(dir, "main.py"))) || candidates[0];
}

function resolveIconPath() {
  const candidates = [
    path.join(__dirname, "assets", "icon.png"),
    path.resolve(__dirname, "..", "frontend", "assets", "logo.jpeg"),
    "/usr/share/icons/hicolor/512x512/apps/actionlens.png",
  ];
  return candidates.find((p) => fs.existsSync(p));
}

function checkHealth(timeoutMs = 1500) {
  return new Promise((resolve) => {
    const req = http.get(`${API_BASE}/api/health`, { timeout: timeoutMs }, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function ensureBackendRunning() {
  if (await checkHealth()) return true;

  const backendDir = resolveBackendDir();
  if (!backendDir || !fs.existsSync(path.join(backendDir, "main.py"))) {
    return false;
  }

  const venvPy = path.join(backendDir, "venv", "bin", "python");
  const pythonBin = fs.existsSync(venvPy) ? venvPy : "python3";

  spawnedBackend = spawn(
    pythonBin,
    ["-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"],
    {
      cwd: backendDir,
      stdio: "ignore",
      detached: false,
    }
  );

  spawnedBackend.on("exit", () => {
    spawnedBackend = null;
  });

  const deadline = Date.now() + 18000;
  while (Date.now() < deadline) {
    if (await checkHealth(1000)) return true;
    await new Promise((r) => setTimeout(r, 350));
  }
  return false;
}

function extractPdfArg(argv) {
  for (const arg of argv.slice(1)) {
    if (!arg || arg.startsWith("-")) continue;
    const resolved = path.resolve(arg);
    if (resolved.toLowerCase().endsWith(".pdf") && fs.existsSync(resolved)) {
      return resolved;
    }
  }
  return null;
}

async function stagePdfForImport(pdfPath) {
  const stat = fs.statSync(pdfPath);
  if (stat.size <= 0) throw new Error("Selected PDF is empty.");
  if (stat.size > MAX_PDF_BYTES) throw new Error("Selected PDF exceeds 12 MB limit.");
  const data = fs.readFileSync(pdfPath);
  if (!data.subarray(0, 1024).toString("latin1").trimStart().startsWith("%PDF-")) {
    throw new Error("Selected file is not a valid PDF document.");
  }

  const form = new FormData();
  form.append("file", new Blob([data], { type: "application/pdf" }), path.basename(pdfPath));
  const resp = await fetch(`${API_BASE}/api/desktop/import`, { method: "POST", body: form });
  const body = await resp.json();
  if (!resp.ok) throw new Error(body.detail || `Import failed (HTTP ${resp.status})`);
  return `${API_BASE}${body.redirect_url || `/app/?view=dashboard&import=${body.import_id}`}`;
}

async function openPdfDialogAndAnalyze() {
  if (!mainWindow) return;
  const res = await dialog.showOpenDialog(mainWindow, {
    title: "Open PDF in ActionLens",
    filters: [{ name: "PDF Documents", extensions: ["pdf"] }],
    properties: ["openFile"],
  });
  if (res.canceled || !res.filePaths.length) return;
  try {
    const url = await stagePdfForImport(res.filePaths[0]);
    mainWindow.loadURL(url);
  } catch (err) {
    dialog.showErrorBox("ActionLens — Could Not Open PDF", err.message);
  }
}

function buildAppMenu() {
  const template = [
    {
      label: "File",
      submenu: [
        {
          label: "Open PDF…",
          accelerator: "CmdOrCtrl+O",
          click: () => openPdfDialogAndAnalyze(),
        },
        {
          label: "Dashboard",
          accelerator: "CmdOrCtrl+D",
          click: () => mainWindow && mainWindow.loadURL(`${API_BASE}/app/?view=dashboard`),
        },
        { type: "separator" },
        { role: "quit", accelerator: "CmdOrCtrl+Q" },
      ],
    },
    {
      label: "Edit",
      submenu: [
        { role: "undo" },
        { role: "redo" },
        { type: "separator" },
        { role: "cut" },
        { role: "copy" },
        { role: "paste" },
        { role: "selectAll" },
      ],
    },
    {
      label: "View",
      submenu: [
        { role: "reload" },
        { role: "forceReload" },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen" },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

async function createMainWindow(initialPdfPath) {
  const backendReady = await ensureBackendRunning();
  if (!backendReady) {
    dialog.showErrorBox(
      "ActionLens — Backend Unavailable",
      "Could not start or reach the ActionLens FastAPI backend on http://127.0.0.1:8000.\n\nEnsure /home/rgukt/Desktop/actionlens/backend is available."
    );
    app.quit();
    return;
  }

  let startUrl = `${API_BASE}/app/?view=dashboard`;
  if (initialPdfPath) {
    try {
      startUrl = await stagePdfForImport(initialPdfPath);
    } catch (err) {
      dialog.showErrorBox("ActionLens — Could Not Open PDF", err.message);
    }
  }

  mainWindow = new BrowserWindow({
    width: 1280,
    height: 840,
    minWidth: 820,
    minHeight: 600,
    title: "ActionLens — Document Intelligence",
    icon: resolveIconPath(),
    backgroundColor: "#0D1B2A",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (!url.startsWith(API_BASE)) {
      shell.openExternal(url);
      return { action: "deny" };
    }
    return { action: "allow" };
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  buildAppMenu();
  await mainWindow.loadURL(startUrl);
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on("second-instance", async (_event, argv) => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
      const pdfArg = extractPdfArg(argv);
      if (pdfArg) {
        try {
          const url = await stagePdfForImport(pdfArg);
          await mainWindow.loadURL(url);
        } catch (err) {
          dialog.showErrorBox("ActionLens — Could Not Open PDF", err.message);
        }
      }
    }
  });

  app.whenReady().then(() => {
    const initialPdf = extractPdfArg(process.argv);
    createMainWindow(initialPdf);
  });

  app.on("window-all-closed", () => {
    if (spawnedBackend) {
      spawnedBackend.kill("SIGTERM");
      spawnedBackend = null;
    }
    if (process.platform !== "darwin") {
      app.quit();
    }
  });
}
