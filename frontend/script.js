/* ActionLens Frontend — Connected to FastAPI + SQLite + Gemini AI (backend env only) */

const isCapacitorNative = () =>
  Boolean(window.Capacitor && typeof window.Capacitor.isNativePlatform === "function" && window.Capacitor.isNativePlatform()) ||
  window.location.protocol === "capacitor:";

function resolveInitialApiBase() {
  const saved = (localStorage.getItem("actionlens_api_base") || "").trim().replace(/\/+$/, "");
  if (saved) return saved;
  if (window.ACTIONLENS_CONFIG && window.ACTIONLENS_CONFIG.apiBase) {
    return String(window.ACTIONLENS_CONFIG.apiBase).trim().replace(/\/+$/, "");
  }
  if (isCapacitorNative()) {
    return "";
  }
  const { protocol, hostname, port } = window.location;
  // Local separate static server (e.g., python3 -m http.server 5500) -> local FastAPI :8000
  if ((hostname === "127.0.0.1" || hostname === "localhost") && port && port !== "8000") {
    return `http://${hostname}:8000`;
  }
  // Same-origin deployment (Vercel proxy /api/* or FastAPI /app/)
  if (protocol === "http:" || protocol === "https:") {
    return window.location.origin;
  }
  return "http://127.0.0.1:8000";
}

let API_BASE = resolveInitialApiBase();

const AUTH_TOKEN_KEY = "actionlens_auth_token";

const state = {
  view: "landing",
  section: "overview",
  user: null,
  pendingSection: null,
  pendingImportId: null,
  pendingDocId: null,
  pendingSharePayload: null,
  documents: [],
  tasks: [],
  samples: {},
  activeDoc: null,
  taskFilter: "all",
  taskSort: "default",
  taskDocFilter: "",
  deferredInstallPrompt: null,
  aiMode: "checking",
  isUploadingPdf: false,
};

const SECTION_META = {
  overview: {
    eyebrow: "YOUR INFORMATION, ORGANIZED",
    title: "Turn information into action.",
    subtitle: "Upload a PDF or paste any notice to uncover verified deadlines, eligibility, and next steps.",
  },
  analyze: {
    eyebrow: "START HERE",
    title: "Analyze a new document.",
    subtitle: "Drop a PDF up to 12 MB, paste announcement text, or load a sample notice.",
  },
  results: {
    eyebrow: "DOCUMENT INTELLIGENCE",
    title: "Analysis results & evidence.",
    subtitle: "Inspect extracted categories, verified quotes, and original page references.",
  },
  checklist: {
    eyebrow: "EXECUTION TRACKER",
    title: "Action checklist.",
    subtitle: "Track priorities, check off completed steps, and manage deadlines across documents.",
  },
  documents: {
    eyebrow: "SQLITE LIBRARY",
    title: "My documents.",
    subtitle: "Search, filter, reopen, or delete your persisted document analyses.",
  },
  assistant: {
    eyebrow: "GROUNDED Q&A",
    title: "AI Document Assistant.",
    subtitle: "Ask questions strictly answered from your saved document with page citations.",
  },
};

const $ = (id) => document.getElementById(id);

const SOURCE_TYPE_LABELS = {
  pdf: "PDF",
  email: "Email",
  whatsapp: "WhatsApp message",
  web: "Website",
  text: "Pasted text",
};

function getSourceLabel(sourceType) {
  return SOURCE_TYPE_LABELS[String(sourceType || "text").toLowerCase()] || "Pasted text";
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(text, isError = false) {
  const el = $("toast");
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("error", isError);
  el.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    el.hidden = true;
  }, 3400);
}

function setMessage(text, type = "info") {
  const el = $("message");
  if (!el) return;
  el.textContent = text;
  el.className = "message" + (type === "error" ? " error" : type === "success" ? " success" : "");
}

function formatDate(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  } catch {
    return iso;
  }
}

function getStoredToken() {
  return (localStorage.getItem(AUTH_TOKEN_KEY) || "").trim();
}

function setStoredToken(token) {
  if (token) localStorage.setItem(AUTH_TOKEN_KEY, token);
  else localStorage.removeItem(AUTH_TOKEN_KEY);
}

async function apiFetch(path, options = {}) {
  if (!API_BASE) {
    throw new Error("Configure your HTTPS ActionLens backend URL first (tap the status pill at the top).");
  }
  const headers = new Headers(options.headers || {});
  const token = getStoredToken();
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const timeoutMs = Number(options.timeoutMs || 90000);
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;

  let resp;
  try {
    resp = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers,
      // On Capacitor Android (https://localhost -> remote HTTPS), Bearer token is used;
      // avoiding third-party cookies prevents WebView CORS/cookie failures.
      credentials: isCapacitorNative() ? "omit" : "include",
      signal: controller ? controller.signal : undefined,
    });
  } catch (err) {
    if (err && err.name === "AbortError") {
      throw new Error("The server took too long to respond. Please try again.");
    }
    throw new Error(`Could not reach ActionLens server (${API_BASE}). Check your internet connection or backend URL.`);
  } finally {
    if (timer) clearTimeout(timer);
  }

  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  if (resp.status === 401 && !path.startsWith("/api/auth/")) {
    handleUnauthorizedSession();
  }
  if (!resp.ok) {
    throw new Error((data && data.detail) || `Request failed (${resp.status})`);
  }
  return data;
}

function uploadPdfWithProgress(blobOrFile, filename, onProgress) {
  return new Promise((resolve, reject) => {
    if (!API_BASE) {
      reject(new Error("Configure your HTTPS ActionLens backend URL first (tap the status pill at the top)."));
      return;
    }
    const form = new FormData();
    form.append("file", blobOrFile, filename || "document.pdf");

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/api/analyze/pdf`, true);
    xhr.timeout = 120000;
    xhr.withCredentials = !isCapacitorNative();

    const token = getStoredToken();
    if (token) {
      xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    }

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && typeof onProgress === "function") {
        const pct = Math.min(100, Math.round((evt.loaded / evt.total) * 100));
        onProgress(pct);
      }
    };

    xhr.upload.onload = () => {
      if (typeof onProgress === "function") onProgress(100);
    };

    xhr.onload = () => {
      let data = null;
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch {
        data = null;
      }
      if (xhr.status === 401) {
        handleUnauthorizedSession();
      }
      if (xhr.status >= 200 && xhr.status < 300 && data) {
        resolve(data);
        return;
      }
      if (xhr.status === 502 || xhr.status === 503 || xhr.status === 504) {
        reject(new Error(`Server or tunnel returned HTTP ${xhr.status}. Make sure the ActionLens backend is running.`));
        return;
      }
      reject(new Error((data && data.detail) || `PDF upload failed (HTTP ${xhr.status || "error"}).`));
    };

    xhr.onerror = () => {
      reject(new Error(`Upload could not reach ${API_BASE}. Check your network connection or backend URL.`));
    };

    xhr.ontimeout = () => {
      reject(new Error("PDF upload and analysis timed out. Try a smaller PDF or retry."));
    };

    xhr.send(form);
  });
}

/* ==================== AUTHENTICATION & PROFILE ==================== */
function updateAuthUI() {
  const user = state.user;
  const signInBtn = $("navSignInBtn");
  const signUpBtn = $("navSignUpBtn");
  const workspaceBtn = $("navWorkspaceBtn");
  const profileWrap = $("profileMenuWrap");

  if (user) {
    if (signInBtn) signInBtn.hidden = true;
    if (signUpBtn) signUpBtn.hidden = true;
    if (workspaceBtn) workspaceBtn.hidden = false;
    if (profileWrap) profileWrap.hidden = false;

    const initial = (user.username || user.email || "U").trim().charAt(0).toUpperCase() || "U";
    if ($("profileInitial")) $("profileInitial").textContent = initial;
    if ($("profileDropdownInitial")) $("profileDropdownInitial").textContent = initial;
    if ($("profileDropdownUsername")) $("profileDropdownUsername").textContent = user.username;
    if ($("profileDropdownEmail")) $("profileDropdownEmail").textContent = user.email;
    if ($("sidebarAvatar")) $("sidebarAvatar").textContent = initial;
    if ($("sidebarUsername")) $("sidebarUsername").textContent = user.username;

    if ($("accountModalInitial")) $("accountModalInitial").textContent = initial;
    if ($("accountModalUsername")) $("accountModalUsername").textContent = user.username;
    if ($("accountModalEmail")) $("accountModalEmail").textContent = user.email;
    if ($("accountModalJoined")) {
      $("accountModalJoined").textContent = user.created_at ? `Member since ${formatDate(user.created_at)}` : "";
    }
  } else {
    if (signInBtn) signInBtn.hidden = false;
    if (signUpBtn) signUpBtn.hidden = false;
    if (workspaceBtn) workspaceBtn.hidden = true;
    if (profileWrap) profileWrap.hidden = true;
    if ($("profileDropdown")) $("profileDropdown").hidden = true;
    if ($("sidebarAvatar")) $("sidebarAvatar").textContent = "AL";
    if ($("sidebarUsername")) $("sidebarUsername").textContent = "Not signed in";
  }
}

function clearPrivateWorkspaceState() {
  state.documents = [];
  state.tasks = [];
  state.activeDoc = null;
  renderActiveDocument(null);
  populateDocumentSelects();
  renderDocumentsLibrary();
  if ($("docCount")) $("docCount").textContent = "0";
  if ($("deadlineCount")) $("deadlineCount").textContent = "0";
  if ($("actionCount")) $("actionCount").textContent = "0";
  if ($("actionSubtext")) $("actionSubtext").textContent = "0 pending · 0 completed";
  if ($("qaCount")) $("qaCount").textContent = "0";
  if ($("navDocBadge")) $("navDocBadge").textContent = "0";
}

function handleUnauthorizedSession() {
  state.user = null;
  setStoredToken("");
  clearPrivateWorkspaceState();
  updateAuthUI();
  if (state.view === "dashboard") {
    openLanding();
    openAuthModal("login", "Your session expired. Please sign in to continue.");
  }
}

async function checkAuthSession() {
  if (!API_BASE) {
    state.user = null;
    updateAuthUI();
    return null;
  }
  try {
    const data = await apiFetch("/api/auth/me");
    state.user = data.user || null;
  } catch {
    state.user = null;
    setStoredToken("");
  }
  updateAuthUI();
  return state.user;
}

function switchAuthTab(mode) {
  const isSignup = mode === "signup";
  $("tabSignIn").classList.toggle("active", !isSignup);
  $("tabSignUp").classList.toggle("active", isSignup);
  $("signInForm").hidden = isSignup;
  $("signUpForm").hidden = !isSignup;
  $("authModalTitle").textContent = isSignup ? "Create Your ActionLens Account" : "Sign In to ActionLens";
  if ($("loginMessage")) $("loginMessage").textContent = "";
  if ($("signupMessage")) $("signupMessage").textContent = "";
}

function updateAuthServerDisplay() {
  const el = $("authCurrentServerUrl");
  if (!el) return;
  el.textContent = API_BASE || "Not configured (tap Server Settings)";
}

function openAuthModal(mode = "login", promptText = "") {
  switchAuthTab(mode);
  updateAuthServerDisplay();
  const noteEl = $("authPromptNote");
  if (noteEl) {
    if (promptText) {
      noteEl.textContent = promptText;
      noteEl.hidden = false;
    } else {
      noteEl.hidden = true;
    }
  }
  $("authModal").hidden = false;
  const focusEl = mode === "signup" ? $("signupUsername") : $("loginIdentifier");
  setTimeout(() => focusEl && focusEl.focus(), 60);
}

async function onAuthSuccess(data, messageText) {
  state.user = data.user;
  if (data.token) setStoredToken(data.token);
  updateAuthUI();
  $("authModal").hidden = true;
  $("loginPassword").value = "";
  $("signupPassword").value = "";
  showToast(messageText);

  if (state.pendingSharePayload) {
    const payload = state.pendingSharePayload;
    state.pendingSharePayload = null;
    await handleNativeMobileShare(payload);
    return;
  }
  if (state.pendingImportId) {
    const imp = state.pendingImportId;
    state.pendingImportId = null;
    await handleDesktopImport(imp);
    return;
  }
  if (state.pendingDocId) {
    const docId = state.pendingDocId;
    state.pendingDocId = null;
    openDashboard("results");
    await openSavedDocument(docId, "results");
    return;
  }
  const targetSection = state.pendingSection || "overview";
  state.pendingSection = null;
  openDashboard(targetSection);
}

async function signOut() {
  try {
    await apiFetch("/api/auth/logout", { method: "POST" });
  } catch {
    // Always clear client state even if offline
  }
  state.user = null;
  state.pendingImportId = null;
  state.pendingDocId = null;
  state.pendingSection = null;
  setStoredToken("");
  clearPrivateWorkspaceState();
  updateAuthUI();
  if ($("accountModal")) $("accountModal").hidden = true;
  window.history.replaceState({}, "", window.location.pathname);
  openLanding();
  showToast("Signed out.");
}

function openBackendSettingsModal() {
  $("backendUrlInput").value = API_BASE || "";
  $("backendConfigStatus").textContent = "";
  $("backendConfigStatus").className = "message";
  $("backendModal").hidden = false;
  setTimeout(() => $("backendUrlInput")?.focus(), 60);
}

function validateBackendUrlInput(raw) {
  const cleaned = String(raw || "").trim().replace(/\/+$/, "");
  if (!/^https?:\/\/.+/i.test(cleaned)) {
    return { ok: false, error: "Enter a valid http:// or https:// URL." };
  }
  if (isCapacitorNative() && !/^https:\/\//i.test(cleaned)) {
    return { ok: false, error: "Android requires an HTTPS backend URL (https://...)." };
  }
  return { ok: true, url: cleaned };
}

async function testBackendHealthUrl(url) {
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), 12000) : null;
  try {
    const r = await fetch(`${url}/api/health`, {
      signal: controller ? controller.signal : undefined,
    });
    const d = await r.json();
    if (!r.ok || d.status !== "ok") {
      throw new Error("Server responded, but /api/health did not return status: ok.");
    }
    return d;
  } catch (err) {
    if (err && err.name === "AbortError") {
      throw new Error("Connection timed out after 12s. Check the URL and ensure the backend is running.");
    }
    throw new Error(`Could not reach ${url}/api/health (${err.message || "network error"}).`);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/* ==================== NAVIGATION ==================== */
function openLanding() {
  state.view = "landing";
  $("landingView").hidden = false;
  $("dashboardView").hidden = true;
  document.body.className = "view-landing";
  closeSidebar();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function openDashboard(section = "overview") {
  if (!state.user && API_BASE) {
    state.pendingSection = section;
    openLanding();
    openAuthModal("login", "Please sign in or create an account to open your ActionLens workspace.");
    return;
  }
  state.view = "dashboard";
  $("landingView").hidden = true;
  $("dashboardView").hidden = false;
  document.body.className = "view-dashboard";
  $("landingLinks")?.classList.remove("open");
  $("landingMenuBtn")?.setAttribute("aria-expanded", "false");
  switchSection(section);
  refreshWorkspace();
}

function switchSection(section) {
  if (section === "checklist") section = "results";
  if (!SECTION_META[section]) section = "overview";
  state.section = section;

  const meta = SECTION_META[section];
  $("pageEyebrow").textContent = meta.eyebrow;
  $("pageTitle").textContent = meta.title;
  $("pageSubtitle").textContent = meta.subtitle;

  const statsEl = $("statsSection");
  if (statsEl) statsEl.hidden = section !== "overview";

  document.querySelectorAll(".nav-item[data-nav]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.nav === section);
  });

  document.querySelectorAll("[data-panel]").forEach((panel) => {
    const allowed = panel.dataset.panel.split(" ");
    panel.hidden = !allowed.includes(section);
  });

  closeSidebar();
  if (section === "documents") renderDocumentsLibrary();
  if (section === "assistant") renderAssistantChat();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function openSidebar() {
  $("sidebar").classList.add("open");
  $("sidebarBackdrop").hidden = false;
  $("sidebarToggle")?.setAttribute("aria-expanded", "true");
}

function closeSidebar() {
  $("sidebar")?.classList.remove("open");
  const bd = $("sidebarBackdrop");
  if (bd) bd.hidden = true;
  $("sidebarToggle")?.setAttribute("aria-expanded", "false");
}

/* ==================== API HEALTH & DATA ==================== */
async function checkHealth() {
  const dot = $("statusDot");
  const text = $("statusText");
  const sideLabel = $("sidebarModeLabel");

  if (!API_BASE) {
    state.aiMode = "unconfigured";
    dot.className = "status-dot fallback";
    text.textContent = "Set HTTPS backend";
    if (sideLabel) sideLabel.textContent = "Configure HTTPS backend";
    return;
  }

  try {
    const data = await apiFetch("/api/health");
    if (data.ai_configured) {
      state.aiMode = "ai";
      dot.className = "status-dot online";
      text.textContent = "AI ready";
      if (sideLabel) sideLabel.textContent = "Workspace connected";
    } else {
      state.aiMode = "rule-based";
      dot.className = "status-dot fallback";
      text.textContent = "Standard mode";
      if (sideLabel) sideLabel.textContent = "Standard local mode";
    }
  } catch {
    state.aiMode = "offline";
    dot.className = "status-dot offline";
    text.textContent = "Backend offline";
    if (sideLabel) sideLabel.textContent = "Start local backend";
  }
}

async function loadStats() {
  if (!API_BASE) return;
  try {
    const s = await apiFetch("/api/stats");
    $("docCount").textContent = s.documents_count ?? 0;
    $("deadlineCount").textContent = s.deadlines_count ?? 0;
    $("actionCount").textContent = s.tasks_total ?? 0;
    $("actionSubtext").textContent = `${s.tasks_pending ?? 0} pending · ${s.tasks_completed ?? 0} completed`;
    $("qaCount").textContent = s.qa_count ?? 0;
    if ($("navDocBadge")) $("navDocBadge").textContent = s.documents_count ?? 0;
  } catch {
    // Keep existing UI counts if API is unreachable
  }
}

async function loadDocuments() {
  if (!API_BASE) return;
  try {
    const data = await apiFetch("/api/documents");
    state.documents = data.documents || [];
    populateDocumentSelects();
    renderRecentDocs();
    renderDocumentsLibrary();
  } catch {
    // Handled gracefully by health indicator
  }
}

async function loadTasks() {
  if (!API_BASE) return;
  try {
    const data = await apiFetch("/api/tasks");
    state.tasks = data.tasks || [];
    renderChecklist();
  } catch {
    // Ignore when offline
  }
}

async function loadSamples() {
  if (!API_BASE) return;
  try {
    const data = await apiFetch("/api/samples");
    state.samples = {};
    (data.samples || []).forEach((s) => {
      state.samples[s.id] = s;
    });
  } catch {
    // Local fallback if backend isn't up yet
  }
}

async function refreshWorkspace() {
  await Promise.all([checkHealth(), loadStats(), loadDocuments(), loadTasks()]);
}

function populateDocumentSelects() {
  const assistantSel = $("assistantDocSelect");
  if (!assistantSel) return;
  const prevAssistant = assistantSel.value || (state.activeDoc ? state.activeDoc.document_id : "");

  assistantSel.innerHTML = `<option value="">Select a document…</option>`;

  state.documents.forEach((doc) => {
    const label = `${doc.title || doc.filename} (${doc.category})`;
    const opt = document.createElement("option");
    opt.value = doc.document_id;
    opt.textContent = label;
    assistantSel.appendChild(opt);
  });

  if (prevAssistant && [...assistantSel.options].some((o) => o.value === prevAssistant)) {
    assistantSel.value = prevAssistant;
  }
}

/* ==================== RENDERING ANALYSIS RESULTS ==================== */
function renderEvidenceList(containerId, countId, items, emptyText, isDeadline = false, isAction = false) {
  const ul = $(containerId);
  const countEl = $(countId);
  ul.innerHTML = "";
  const list = Array.isArray(items) ? items : [];
  if (countEl) countEl.textContent = list.length;

  if (!list.length) {
    const li = document.createElement("li");
    li.className = "muted";
    li.textContent = emptyText;
    ul.appendChild(li);
    return;
  }

  list.forEach((raw) => {
    const item = typeof raw === "string" ? { text: raw } : raw;
    const li = document.createElement("li");
    li.className = "ev-item";

    const main = document.createElement("div");
    main.className = "ev-main";
    main.textContent = isAction ? (item.title || item.text || "") : (item.text || item.date || "");
    li.appendChild(main);

    if (isAction && item.description) {
      const desc = document.createElement("div");
      desc.className = "task-desc";
      desc.textContent = item.description;
      li.appendChild(desc);
    }

    const meta = document.createElement("div");
    meta.className = "ev-meta";

    if (isDeadline && item.date) {
      const dchip = document.createElement("span");
      dchip.className = "date-chip";
      dchip.textContent = item.date;
      meta.appendChild(dchip);
    }

    if (isAction && item.priority) {
      const pchip = document.createElement("span");
      pchip.className = `priority-chip priority-${item.priority}`;
      pchip.textContent = item.priority;
      meta.appendChild(pchip);
    }

    if (isAction && item.due_date) {
      const due = document.createElement("span");
      due.className = "date-chip";
      due.textContent = `Due: ${item.due_date}`;
      meta.appendChild(due);
    }

    if (item.page) {
      const pbtn = document.createElement("button");
      pbtn.type = "button";
      pbtn.className = "page-btn";
      pbtn.textContent = `Page ${item.page}`;
      pbtn.addEventListener("click", () => openEvidenceModal(item.page, item.evidence || item.text || item.title));
      meta.appendChild(pbtn);
    }

    if (item.verified) {
      const vchip = document.createElement("span");
      vchip.className = "verified-chip";
      vchip.textContent = "✓ Verified";
      meta.appendChild(vchip);
    }

    if (meta.childElementCount > 0) {
      li.appendChild(meta);
    }

    // For non-paginated text sources (emails, WhatsApp, web, pasted text), show quoted evidence inline
    if (!item.page && item.evidence && item.evidence.trim() && item.evidence.trim() !== main.textContent.trim()) {
      const q = document.createElement("div");
      q.className = "ev-quote-inline";
      q.textContent = `“${item.evidence.trim()}”`;
      li.appendChild(q);
    }
    ul.appendChild(li);
  });
}

function _deadlineSortValue(due) {
  if (!due) return Number.MAX_SAFE_INTEGER;
  const parsed = Date.parse(due);
  return Number.isNaN(parsed) ? Number.MAX_SAFE_INTEGER - 1 : parsed;
}

function renderActionItemsList(containerId, countId, tasks, fallbackItems) {
  const ul = $(containerId);
  const countEl = $(countId);
  ul.innerHTML = "";
  const rawList = Array.isArray(tasks) && tasks.length ? tasks : (Array.isArray(fallbackItems) ? fallbackItems : []);

  const controlsEl = $("inlineTaskControls");
  const addFormEl = $("inlineAddTaskForm");
  const hasRealTasks = Boolean(state.activeDoc && state.activeDoc.document_id);
  if (controlsEl) controlsEl.hidden = !hasRealTasks || !rawList.length;
  if (addFormEl) addFormEl.hidden = !hasRealTasks;

  const filtered = rawList.filter((t) => {
    if (!t || typeof t === "string") return true;
    if (state.taskFilter === "pending") return !t.completed;
    if (state.taskFilter === "completed") return Boolean(t.completed);
    return true;
  });

  const list = [...filtered];
  if (state.taskSort === "deadline") {
    list.sort((a, b) => _deadlineSortValue(a.due_date) - _deadlineSortValue(b.due_date));
  }

  if (countEl) countEl.textContent = list.length;

  if (!list.length) {
    const li = document.createElement("li");
    li.className = "muted";
    li.textContent = rawList.length ? "No tasks match this filter." : "Not mentioned in the document.";
    ul.appendChild(li);
    return;
  }

  list.forEach((raw) => {
    const task = typeof raw === "string" ? { title: raw } : raw;
    const hasId = Boolean(task.id);
    const isDone = Boolean(task.completed);
    const li = document.createElement("li");
    li.className = "ev-item action-ev-item" + (isDone ? " done" : "");

    if (hasId) {
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "task-check";
      cb.checked = isDone;
      cb.setAttribute("aria-label", isDone ? "Mark task pending" : "Mark task completed");
      cb.addEventListener("change", () => toggleTask(task.id, cb.checked));
      li.appendChild(cb);
    }

    const body = document.createElement("div");
    body.className = "action-ev-body";

    const titleRow = document.createElement("div");
    titleRow.className = "task-title-row";
    if (isDone) {
      const tick = document.createElement("span");
      tick.className = "green-tick";
      tick.textContent = "✓";
      tick.setAttribute("aria-hidden", "true");
      titleRow.appendChild(tick);
    }
    const main = document.createElement("div");
    main.className = "ev-main";
    main.textContent = task.title || task.text || "";
    titleRow.appendChild(main);
    body.appendChild(titleRow);

    if (task.description) {
      const desc = document.createElement("div");
      desc.className = "task-desc";
      desc.textContent = task.description;
      body.appendChild(desc);
    }

    const meta = document.createElement("div");
    meta.className = "ev-meta";

    if (hasId) {
      const statusBadge = document.createElement("span");
      statusBadge.className = `task-status-badge ${isDone ? "completed" : "pending"}`;
      statusBadge.textContent = isDone ? "✓ Completed" : "Pending";
      meta.appendChild(statusBadge);
    }

    if (task.priority) {
      const pchip = document.createElement("span");
      pchip.className = `priority-chip priority-${task.priority}`;
      pchip.textContent = task.priority;
      meta.appendChild(pchip);
    }

    if (task.due_date) {
      const due = document.createElement("span");
      due.className = "date-chip";
      due.textContent = `Due: ${task.due_date}`;
      meta.appendChild(due);
    }

    const pageNum = task.source_page || task.page;
    if (pageNum) {
      const pbtn = document.createElement("button");
      pbtn.type = "button";
      pbtn.className = "page-btn";
      pbtn.textContent = `Page ${pageNum}`;
      pbtn.addEventListener("click", () => openEvidenceModal(pageNum, task.evidence_quote || task.evidence || task.title));
      meta.appendChild(pbtn);
    }

    if (hasId) {
      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "task-toggle-btn" + (isDone ? " is-done" : "");
      toggleBtn.textContent = isDone ? "Mark Pending" : "Mark as Completed";
      toggleBtn.addEventListener("click", () => toggleTask(task.id, !isDone));
      meta.appendChild(toggleBtn);

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "page-btn";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => editTaskInline(task));
      meta.appendChild(editBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "task-delete";
      delBtn.setAttribute("aria-label", "Delete task");
      delBtn.textContent = "×";
      delBtn.addEventListener("click", () => removeTask(task.id));
      meta.appendChild(delBtn);
    }

    if (meta.childElementCount > 0) {
      body.appendChild(meta);
    }

    li.appendChild(body);
    ul.appendChild(li);
  });
}

function renderActiveDocument(doc) {
  state.activeDoc = doc;
  const catBadge = $("docCategoryBadge");
  const srcBadge = $("docSourceBadge");
  const modeBadge = $("docModeBadge");

  if (!doc) {
    catBadge.hidden = true;
    if (srcBadge) srcBadge.hidden = true;
    modeBadge.hidden = true;
    $("resultDocTitle").textContent = "Analysis results";
    $("resultDocMeta").textContent = "Upload or select a document to view structured intelligence and page-backed evidence.";
    $("docSummary").textContent = "No document analyzed yet.";
    $("copyChecklistBtn").disabled = true;
    $("downloadReportBtn").disabled = true;
    $("deleteActiveDocBtn").disabled = true;
    return;
  }

  catBadge.textContent = doc.category || "Other";
  catBadge.hidden = false;

  if (srcBadge) {
    const sType = String(doc.source_type || "text").toLowerCase();
    srcBadge.textContent = getSourceLabel(sType);
    srcBadge.className = `source-badge ${sType}`;
    srcBadge.hidden = false;
  }

  const isAi = doc.analysis_mode === "gemini";
  modeBadge.textContent = isAi ? "AI Analyzed" : "Standard";
  modeBadge.className = "mode-badge" + (isAi ? " gemini" : "");
  modeBadge.hidden = false;

  $("resultDocTitle").textContent = doc.title || doc.filename || "Analyzed Document";
  const parts = [doc.filename, getSourceLabel(doc.source_type)];
  if (doc.source_type === "pdf" && doc.page_count) {
    parts.push(`${doc.page_count} page${doc.page_count === 1 ? "" : "s"}`);
  }
  if (doc.created_at) parts.push(formatDate(doc.created_at));
  $("resultDocMeta").textContent = parts.filter(Boolean).join(" · ");

  $("docSummary").textContent = doc.summary || "No summary returned for this content.";
  const rawNotice = doc.notice || "Always verify extracted details against the original source.";
  $("notice").textContent = rawNotice.replace(/\s*with Gemini\s*\([^)]*\)/gi, " with AI");

  renderEvidenceList("deadlines", "countDeadlines", doc.deadline_items || doc.deadlines, "Not mentioned in the document.", true, false);
  renderEvidenceList("eligibility", "countEligibility", doc.eligibility_items || doc.eligibility, "Not mentioned in the document.");
  renderEvidenceList("requirements", "countRequirements", doc.requirement_items || doc.requirements, "Not mentioned in the document.");
  renderEvidenceList("instructions", "countInstructions", doc.instruction_items || doc.instructions, "Not mentioned in the document.");
  renderEvidenceList("conditions", "countConditions", doc.condition_items || doc.important_conditions, "Not mentioned in the document.");
  renderActionItemsList("actions", "countActions", doc.tasks, doc.action_items || doc.actions);

  $("copyChecklistBtn").disabled = false;
  $("downloadReportBtn").disabled = false;
  $("deleteActiveDocBtn").disabled = false;
  $("answer").hidden = true;
  $("answer").textContent = "";

  const assistantSel = $("assistantDocSelect");
  if (assistantSel && doc.document_id) {
    assistantSel.value = doc.document_id;
  }
  renderAssistantChat();
}

/* ==================== EVIDENCE MODAL ==================== */
function openEvidenceModal(pageNum, quote) {
  if (!state.activeDoc) {
    showToast("Open a document first to inspect page text.", true);
    return;
  }
  const pages = state.activeDoc.pages || [];
  const pageObj = pages.find((p) => Number(p.page) === Number(pageNum)) || pages[0];
  const pageText = pageObj ? pageObj.text : (state.activeDoc.source_text || "Source text unavailable.");

  $("evidenceModalTitle").textContent = `${state.activeDoc.filename} — Page ${pageNum}`;
  $("evidencePageMeta").textContent = `EXTRACTED TEXT · PAGE ${pageNum}`;

  const qBanner = $("evidenceQuoteBanner");
  const pre = $("evidencePageContent");

  if (quote && quote.trim()) {
    qBanner.hidden = false;
    $("evidenceQuoteText").textContent = `“${quote.trim()}”`;
    const escapedText = escapeHtml(pageText);
    const trimmed = quote.trim();
    const idx = pageText.toLowerCase().indexOf(trimmed.toLowerCase());
    if (idx !== -1) {
      const before = escapeHtml(pageText.slice(0, idx));
      const match = escapeHtml(pageText.slice(idx, idx + trimmed.length));
      const after = escapeHtml(pageText.slice(idx + trimmed.length));
      pre.innerHTML = `${before}<mark class="highlight-mark">${match}</mark>${after}`;
    } else {
      pre.innerHTML = escapedText;
    }
  } else {
    qBanner.hidden = true;
    pre.textContent = pageText;
  }

  $("evidenceModal").hidden = false;
}

/* ==================== DOCUMENTS & CHECKLIST RENDERING ==================== */
function createDocCard(doc) {
  const card = document.createElement("article");
  card.className = "doc-card";
  const done = doc.completed_task_count || 0;
  const total = doc.task_count || 0;
  const srcType = String(doc.source_type || "text").toLowerCase();
  const srcLabel = getSourceLabel(srcType);
  card.innerHTML = `
    <div class="doc-card-top">
      <div class="badge-row">
        <span class="category-badge">${escapeHtml(doc.category || "Other")}</span>
        <span class="source-badge ${escapeHtml(srcType)}">${escapeHtml(srcLabel)}</span>
      </div>
      <span class="mode-badge ${doc.analysis_mode === "gemini" ? "gemini" : ""}">${doc.analysis_mode === "gemini" ? "AI" : "Standard"}</span>
    </div>
    <h3>${escapeHtml(doc.title || doc.filename)}</h3>
    <div class="doc-card-file">${escapeHtml(doc.filename)} · ${escapeHtml(formatDate(doc.created_at))}</div>
    <p class="doc-card-summary">${escapeHtml(doc.summary || "")}</p>
    <div class="doc-card-stats">
      <span>◷ ${doc.deadline_count ?? (doc.deadlines || []).length} dates</span>
      <span>✓ ${done}/${total} tasks</span>
      ${srcType === "pdf" ? `<span>▤ ${doc.page_count || 1}p</span>` : ""}
    </div>
    <div class="doc-card-actions">
      <button type="button" class="btn btn-navy btn-sm" data-open-doc="${escapeHtml(doc.document_id)}">Open Analysis</button>
      <button type="button" class="btn btn-danger-outline btn-sm" data-delete-doc="${escapeHtml(doc.document_id)}">Delete</button>
    </div>
  `;
  card.querySelector("[data-open-doc]").addEventListener("click", () => openSavedDocument(doc.document_id, "results"));
  card.querySelector("[data-delete-doc]").addEventListener("click", () => removeDocument(doc.document_id));
  return card;
}

function renderRecentDocs() {
  const grid = $("recentDocsGrid");
  if (!grid) return;
  grid.innerHTML = "";
  const recent = state.documents.slice(0, 3);
  if (!recent.length) {
    grid.innerHTML = `<div class="empty-state">No documents saved yet. Upload a PDF or try a sample notice above to get started.</div>`;
    return;
  }
  recent.forEach((doc) => grid.appendChild(createDocCard(doc)));
}

function renderDocumentsLibrary() {
  const grid = $("allDocsGrid");
  grid.innerHTML = "";
  const q = ($("docSearchInput")?.value || "").trim().toLowerCase();
  const cat = $("docCategoryFilter")?.value || "";

  const filtered = state.documents.filter((d) => {
    if (cat && d.category !== cat) return false;
    if (q) {
      const hay = `${d.title} ${d.filename} ${d.summary} ${d.category}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    grid.innerHTML = `<div class="empty-state">No matching documents found.</div>`;
    return;
  }
  filtered.forEach((doc) => grid.appendChild(createDocCard(doc)));
}

function renderChecklist() {
  // Checklist panel removed; action tasks are rendered inside Analysis Results -> Suggested Actions
}

function renderAssistantChat() {
  const box = $("chatHistory");
  const ctxLabel = $("assistantContextLabel");
  if (!box) return;
  box.innerHTML = "";
  const doc = state.activeDoc;
  if (!doc) {
    if (ctxLabel) ctxLabel.textContent = "No document selected — choose one above or analyze a new document.";
    box.innerHTML = `<div class="empty-state">Select or analyze a document above to start chatting with it.</div>`;
    return;
  }

  if (ctxLabel) {
    ctxLabel.textContent = `Active context: ${doc.title || doc.filename} · ${doc.category || "Other"} (${getSourceLabel(doc.source_type)})`;
  }

  const history = doc.qa_history || [];
  if (!history.length) {
    box.innerHTML = `<div class="empty-state">Ask any question about <strong>${escapeHtml(doc.title || doc.filename)}</strong>. Responses stay strictly grounded in this document.</div>`;
    return;
  }

  [...history].reverse().forEach((item) => {
    const wrap = document.createElement("div");
    wrap.className = "chat-exchange";

    const qEl = document.createElement("div");
    qEl.className = "chat-q";
    const qMeta = document.createElement("div");
    qMeta.className = "chat-bubble-meta";
    qMeta.textContent = "You";
    const qBody = document.createElement("div");
    qBody.textContent = item.question;
    qEl.appendChild(qMeta);
    qEl.appendChild(qBody);
    wrap.appendChild(qEl);

    const aEl = document.createElement("div");
    aEl.className = "chat-a";
    const aMeta = document.createElement("div");
    aMeta.className = "chat-bubble-meta";
    aMeta.textContent = "ActionLens Assistant";
    const aBody = document.createElement("div");
    aBody.textContent = item.answer;
    aEl.appendChild(aMeta);
    aEl.appendChild(aBody);

    const evList = item.evidence || [];
    if (evList.length) {
      const evContainer = document.createElement("div");
      evContainer.className = "chat-evidence";
      evList.forEach((ev) => {
        const row = document.createElement("div");
        row.className = "chat-ev-quote";
        if (ev.page) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "page-btn";
          btn.textContent = `Page ${ev.page}`;
          btn.addEventListener("click", () => openEvidenceModal(ev.page, ev.quote));
          row.appendChild(btn);
        }
        const span = document.createElement("span");
        span.textContent = `“${ev.quote || ""}”`;
        row.appendChild(span);
        evContainer.appendChild(row);
      });
      aEl.appendChild(evContainer);
    }

    wrap.appendChild(aEl);
    box.appendChild(wrap);
  });
  box.scrollTop = box.scrollHeight;
}

/* ==================== ACTIONS ==================== */
function getUserProfile() {
  return {};
}

async function analyzeText() {
  const text = $("pastedText").value.trim();
  const filename = $("pasteFilename").value.trim() || "Pasted announcement";
  if (!text) {
    setMessage("Please paste some document text first.", "error");
    return;
  }

  $("analyzeText").disabled = true;
  setMessage("Analyzing document text and verifying page citations…");
  try {
    const doc = await apiFetch("/api/analyze/text", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, filename, user_profile: getUserProfile() }),
    });
    renderActiveDocument(doc);
    await Promise.all([loadStats(), loadDocuments(), loadTasks()]);
    setMessage("Analysis complete and saved to SQLite.", "success");
    showToast(`Analyzed “${doc.title || doc.filename}”`);
    switchSection("results");
  } catch (err) {
    setMessage(`${err.message}. Make sure the FastAPI backend is running.`, "error");
    showToast(err.message, true);
  } finally {
    $("analyzeText").disabled = false;
  }
}

async function analyzePdf(file) {
  if (!file || state.isUploadingPdf) return;
  const isPdf = file.type === "application/pdf" || (file.name && file.name.toLowerCase().endsWith(".pdf"));
  if (!isPdf) {
    setMessage("Please choose a valid PDF file.", "error");
    return;
  }
  if (file.size > 12 * 1024 * 1024) {
    setMessage("PDF exceeds the 12 MB limit.", "error");
    return;
  }

  state.isUploadingPdf = true;
  const displayName = file.name || "Document.pdf";
  $("dropzoneTitle").textContent = `Reading: ${displayName}`;
  setMessage("Preparing PDF for upload…");

  try {
    // Materialize into memory immediately so Android WebView content:// URIs never fail mid-stream
    const buffer = await file.arrayBuffer();
    const blob = new Blob([buffer], { type: "application/pdf" });

    $("dropzoneTitle").textContent = `Uploading: ${displayName} (0%)`;
    setMessage(`Uploading ${displayName}…`);

    const doc = await uploadPdfWithProgress(blob, displayName, (pct) => {
      if (pct < 100) {
        $("dropzoneTitle").textContent = `Uploading: ${displayName} (${pct}%)`;
        setMessage(`Uploading PDF… ${pct}%`);
      } else {
        $("dropzoneTitle").textContent = `Analyzing: ${displayName}`;
        setMessage("PDF uploaded. Extracting text and running AI analysis…");
      }
    });

    renderActiveDocument(doc);
    await Promise.all([loadStats(), loadDocuments(), loadTasks()]);
    setMessage("PDF analyzed and saved to SQLite.", "success");
    showToast(`Analyzed PDF “${doc.filename}”`);
    switchSection("results");
  } catch (err) {
    setMessage(err.message || "PDF upload failed.", "error");
    showToast(err.message || "PDF upload failed.", true);
  } finally {
    state.isUploadingPdf = false;
    $("dropzoneTitle").textContent = "Drop your PDF here";
    $("pdfFile").value = "";
  }
}

async function editTaskInline(task) {
  const newTitle = window.prompt("Edit task title:", task.title || "");
  if (newTitle === null) return;
  const cleanTitle = newTitle.trim();
  if (!cleanTitle) {
    showToast("Task title cannot be empty.", true);
    return;
  }
  const newDue = window.prompt("Edit due date (leave blank for none):", task.due_date || "");
  if (newDue === null) return;
  try {
    const updated = await apiFetch(`/api/tasks/${encodeURIComponent(task.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: cleanTitle, due_date: newDue.trim() || null }),
    });
    if (state.activeDoc && Array.isArray(state.activeDoc.tasks)) {
      const idx = state.activeDoc.tasks.findIndex((t) => t.id === task.id);
      if (idx !== -1) {
        state.activeDoc.tasks[idx] = { ...state.activeDoc.tasks[idx], ...updated };
        renderActionItemsList("actions", "countActions", state.activeDoc.tasks, state.activeDoc.action_items);
      }
    }
    await Promise.all([loadTasks(), loadStats(), loadDocuments()]);
    showToast("Task updated.");
  } catch (err) {
    showToast(err.message, true);
  }
}

async function openSavedDocument(docId, targetSection = "results") {
  try {
    const doc = await apiFetch(`/api/documents/${encodeURIComponent(docId)}`);
    renderActiveDocument(doc);
    if (targetSection) switchSection(targetSection);
  } catch (err) {
    showToast(err.message, true);
  }
}

async function removeDocument(docId) {
  try {
    await apiFetch(`/api/documents/${encodeURIComponent(docId)}`, { method: "DELETE" });
    if (state.activeDoc && state.activeDoc.document_id === docId) {
      renderActiveDocument(null);
    }
    await Promise.all([loadStats(), loadDocuments(), loadTasks()]);
    showToast("Document deleted.");
  } catch (err) {
    showToast(err.message, true);
  }
}

async function toggleTask(taskId, completed) {
  try {
    const updated = await apiFetch(`/api/tasks/${encodeURIComponent(taskId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ completed }),
    });

    // Keep active document's Suggested Actions card in sync immediately
    if (state.activeDoc && Array.isArray(state.activeDoc.tasks)) {
      const idx = state.activeDoc.tasks.findIndex((t) => t.id === taskId);
      if (idx !== -1) {
        state.activeDoc.tasks[idx] = { ...state.activeDoc.tasks[idx], completed: Boolean(updated.completed) };
        renderActionItemsList("actions", "countActions", state.activeDoc.tasks, state.activeDoc.action_items);
      }
    }

    await Promise.all([loadTasks(), loadStats(), loadDocuments()]);
    showToast(updated.completed ? "Task marked as completed." : "Task reverted to pending.");
  } catch (err) {
    showToast(err.message, true);
  }
}

async function removeTask(taskId) {
  try {
    await apiFetch(`/api/tasks/${encodeURIComponent(taskId)}`, { method: "DELETE" });
    if (state.activeDoc && Array.isArray(state.activeDoc.tasks)) {
      state.activeDoc.tasks = state.activeDoc.tasks.filter((t) => t.id !== taskId);
      renderActionItemsList("actions", "countActions", state.activeDoc.tasks, state.activeDoc.action_items);
    }
    await Promise.all([loadTasks(), loadStats(), loadDocuments()]);
    showToast("Task removed.");
  } catch (err) {
    showToast(err.message, true);
  }
}

async function askInlineQuestion() {
  if (!state.activeDoc) {
    $("answer").hidden = false;
    $("answer").textContent = "Analyze or select a document first.";
    return;
  }
  const question = $("question").value.trim();
  if (!question) return;

  $("answer").hidden = false;
  $("answer").textContent = "Searching verified document text…";
  try {
    const data = await apiFetch(`/api/documents/${encodeURIComponent(state.activeDoc.document_id)}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    const evText = (data.evidence || [])
      .map((ev) => `• ${ev.page ? `[Page ${ev.page}] ` : ""}${ev.quote}`)
      .join("\n");
    $("answer").textContent = `${data.answer}${evText ? `\n\nEvidence:\n${evText}` : ""}`;
    await openSavedDocument(state.activeDoc.document_id, null);
    await loadStats();
  } catch (err) {
    $("answer").textContent = err.message;
  }
}

async function askAssistantQuestion(question) {
  const docId = $("assistantDocSelect").value || (state.activeDoc && state.activeDoc.document_id);
  if (!docId) {
    showToast("Select a document first.", true);
    return;
  }
  const cleanQ = question.trim();
  if (!cleanQ) return;

  const box = $("chatHistory");
  const emptyEl = box.querySelector(".empty-state");
  if (emptyEl) emptyEl.remove();

  const pendingWrap = document.createElement("div");
  pendingWrap.className = "chat-exchange";
  const uEl = document.createElement("div");
  uEl.className = "chat-q";
  uEl.innerHTML = `<div class="chat-bubble-meta">You</div><div>${escapeHtml(cleanQ)}</div>`;
  const tEl = document.createElement("div");
  tEl.className = "chat-a chat-a-thinking";
  tEl.innerHTML = `<div class="chat-bubble-meta">ActionLens Assistant</div><div>Reading document context and verifying evidence…</div>`;
  pendingWrap.appendChild(uEl);
  pendingWrap.appendChild(tEl);
  box.appendChild(pendingWrap);
  box.scrollTop = box.scrollHeight;

  $("assistantSendBtn").disabled = true;
  $("assistantInput").value = "";
  try {
    await apiFetch(`/api/documents/${encodeURIComponent(docId)}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: cleanQ }),
    });
    const doc = await apiFetch(`/api/documents/${encodeURIComponent(docId)}`);
    renderActiveDocument(doc);
    await loadStats();
  } catch (err) {
    pendingWrap.remove();
    showToast(err.message, true);
  } finally {
    $("assistantSendBtn").disabled = false;
  }
}

function buildReportText(doc) {
  const lines = [
    `ACTIONLENS DOCUMENT REPORT`,
    `Title: ${doc.title || doc.filename}`,
    `File: ${doc.filename}`,
    `Category: ${doc.category}`,
    `Analysis Mode: ${doc.analysis_mode}`,
    ``,
    `SUMMARY`,
    doc.summary || "N/A",
    ``,
    `DEADLINES`,
    ...(doc.deadline_items || []).map((i) => `- ${i.date ? `[${i.date}] ` : ""}${i.text}${i.page ? ` (Page ${i.page})` : ""}`),
    ``,
    `ELIGIBILITY`,
    ...(doc.eligibility_items || []).map((i) => `- ${i.text}${i.page ? ` (Page ${i.page})` : ""}`),
    ``,
    `REQUIRED DOCUMENTS`,
    ...(doc.requirement_items || []).map((i) => `- ${i.text}${i.page ? ` (Page ${i.page})` : ""}`),
    ``,
    `INSTRUCTIONS`,
    ...(doc.instruction_items || []).map((i) => `- ${i.text}${i.page ? ` (Page ${i.page})` : ""}`),
    ``,
    `IMPORTANT CONDITIONS`,
    ...(doc.condition_items || []).map((i) => `- ${i.text}${i.page ? ` (Page ${i.page})` : ""}`),
    ``,
    `ACTION CHECKLIST`,
    ...(doc.action_items || []).map((a) => `[ ] (${a.priority.toUpperCase()}) ${a.title}${a.due_date ? ` — Due ${a.due_date}` : ""}${a.page ? ` (Page ${a.page})` : ""}`),
    ``,
    `Note: ${doc.notice || "Verify all extracted details against the original document."}`,
  ];
  return lines.join("\n");
}

/* ==================== PWA ==================== */
function setupPwa() {
  if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "127.0.0.1" || location.hostname === "localhost")) {
    navigator.serviceWorker.register("sw.js").catch(() => {});
  }
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    state.deferredInstallPrompt = event;
    const btn = $("installPwaBtn");
    if (btn) btn.hidden = false;
  });
}

/* ==================== EVENT BINDINGS ==================== */
function bindEvents() {
  // Landing <-> Dashboard & Auth actions
  document.querySelectorAll('[data-action="open-dashboard"]').forEach((btn) => {
    btn.addEventListener("click", () => openDashboard(btn.dataset.section || "overview"));
  });
  document.querySelectorAll('[data-action="open-auth"]').forEach((btn) => {
    btn.addEventListener("click", () => openAuthModal(btn.dataset.authMode || "login"));
  });
  document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchAuthTab(btn.dataset.authTab));
  });
  document.querySelectorAll("[data-toggle-pw]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const input = $(btn.dataset.togglePw);
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
      btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
    });
  });

  $("signInForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const identifier = $("loginIdentifier").value.trim();
    const password = $("loginPassword").value;
    const msgEl = $("loginMessage");
    msgEl.className = "message";
    msgEl.textContent = "Signing in…";
    $("loginSubmitBtn").disabled = true;
    try {
      const data = await apiFetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ identifier, password }),
      });
      await onAuthSuccess(data, `Welcome back, ${data.user.username}!`);
    } catch (err) {
      msgEl.className = "message error";
      msgEl.textContent = err.message;
    } finally {
      $("loginSubmitBtn").disabled = false;
    }
  });

  $("signUpForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const username = $("signupUsername").value.trim();
    const email = $("signupEmail").value.trim();
    const password = $("signupPassword").value;
    const msgEl = $("signupMessage");
    msgEl.className = "message";
    msgEl.textContent = "Creating your account…";
    $("signupSubmitBtn").disabled = true;
    try {
      const data = await apiFetch("/api/auth/signup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, email, password }),
      });
      await onAuthSuccess(data, `Account created! Welcome, ${data.user.username}.`);
    } catch (err) {
      msgEl.className = "message error";
      msgEl.textContent = err.message;
    } finally {
      $("signupSubmitBtn").disabled = false;
    }
  });

  // Profile avatar dropdown & Sign Out
  $("profileAvatarBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const dd = $("profileDropdown");
    const open = dd.hidden;
    dd.hidden = !open;
    $("profileAvatarBtn").setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("click", (e) => {
    const wrap = $("profileMenuWrap");
    const dd = $("profileDropdown");
    if (dd && !dd.hidden && wrap && !wrap.contains(e.target)) {
      dd.hidden = true;
      $("profileAvatarBtn")?.setAttribute("aria-expanded", "false");
    }
  });
  $("myAccountBtn")?.addEventListener("click", () => {
    if ($("profileDropdown")) $("profileDropdown").hidden = true;
    if ($("accountModal")) $("accountModal").hidden = false;
  });
  $("signOutBtn")?.addEventListener("click", signOut);
  $("accountModalSignOutBtn")?.addEventListener("click", signOut);

  document.querySelectorAll('[data-action="go-landing"]').forEach((el) => {
    el.addEventListener("click", (e) => {
      e.preventDefault();
      openLanding();
    });
  });

  // Landing mobile menu
  $("landingMenuBtn")?.addEventListener("click", () => {
    const links = $("landingLinks");
    const open = links.classList.toggle("open");
    $("landingMenuBtn").setAttribute("aria-expanded", String(open));
  });

  // Sidebar navigation
  document.querySelectorAll("[data-nav]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (state.view !== "dashboard") openDashboard(btn.dataset.nav);
      else switchSection(btn.dataset.nav);
    });
  });
  $("sidebarToggle")?.addEventListener("click", openSidebar);
  $("sidebarClose")?.addEventListener("click", closeSidebar);
  $("sidebarBackdrop")?.addEventListener("click", closeSidebar);

  // Drag & drop PDF upload
  const dropzone = $("dropzone");
  ["dragenter", "dragover"].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
    });
  });
  dropzone.addEventListener("drop", (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) analyzePdf(file);
  });
  $("pdfFile").addEventListener("change", (e) => analyzePdf(e.target.files[0]));

  // Paste & samples
  $("analyzeText").addEventListener("click", analyzeText);
  $("clearPasteBtn").addEventListener("click", () => {
    $("pastedText").value = "";
    $("pasteFilename").value = "";
    setMessage("");
  });
  document.querySelectorAll("[data-sample]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!Object.keys(state.samples).length) await loadSamples();
      const sample = state.samples[btn.dataset.sample];
      if (!sample) {
        showToast("Start the backend server to load sample documents.", true);
        return;
      }
      $("pasteFilename").value = sample.filename;
      $("pastedText").value = sample.text;
      setMessage(`Loaded sample: ${sample.label}. Click "Analyze pasted text →".`);
    });
  });

  // Results buttons
  $("copyChecklistBtn").addEventListener("click", async () => {
    if (!state.activeDoc) return;
    try {
      await navigator.clipboard.writeText(buildReportText(state.activeDoc));
      showToast("Checklist & report copied to clipboard!");
    } catch {
      showToast("Could not copy to clipboard.", true);
    }
  });
  $("downloadReportBtn").addEventListener("click", () => {
    if (!state.activeDoc) return;
    const blob = new Blob([buildReportText(state.activeDoc)], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${(state.activeDoc.filename || "actionlens").replace(/\.[^.]+$/, "")}_report.txt`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("Report downloaded.");
  });
  $("deleteActiveDocBtn").addEventListener("click", () => {
    if (state.activeDoc) removeDocument(state.activeDoc.document_id);
  });

  // Inline Q&A
  $("askButton").addEventListener("click", askInlineQuestion);
  $("question").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      askInlineQuestion();
    }
  });

  // Inline task controls inside Analysis Results -> Suggested Actions
  document.querySelectorAll("[data-inline-task-filter]").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll("[data-inline-task-filter]").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.taskFilter = tab.dataset.inlineTaskFilter;
      if (state.activeDoc) {
        renderActionItemsList("actions", "countActions", state.activeDoc.tasks, state.activeDoc.action_items);
      }
    });
  });
  $("inlineTaskSort")?.addEventListener("change", (e) => {
    state.taskSort = e.target.value;
    if (state.activeDoc) {
      renderActionItemsList("actions", "countActions", state.activeDoc.tasks, state.activeDoc.action_items);
    }
  });
  $("inlineAddTaskForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeDoc || !state.activeDoc.document_id) return;
    const title = $("inlineNewTaskTitle").value.trim();
    if (!title) return;
    try {
      const created = await apiFetch(`/api/documents/${encodeURIComponent(state.activeDoc.document_id)}/tasks`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title,
          priority: $("inlineNewTaskPriority").value,
          due_date: $("inlineNewTaskDue").value.trim() || null,
        }),
      });
      state.activeDoc.tasks = [...(state.activeDoc.tasks || []), created];
      renderActionItemsList("actions", "countActions", state.activeDoc.tasks, state.activeDoc.action_items);
      $("inlineNewTaskTitle").value = "";
      $("inlineNewTaskDue").value = "";
      await Promise.all([loadTasks(), loadStats(), loadDocuments()]);
      showToast("Task added.");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Documents library search/filter
  $("docSearchInput").addEventListener("input", renderDocumentsLibrary);
  $("docCategoryFilter").addEventListener("change", renderDocumentsLibrary);

  // Assistant
  $("assistantDocSelect").addEventListener("change", (e) => {
    if (e.target.value) openSavedDocument(e.target.value, "assistant");
  });
  document.querySelectorAll("[data-prompt]").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("assistantInput").value = chip.dataset.prompt;
      askAssistantQuestion(chip.dataset.prompt);
    });
  });
  $("assistantForm").addEventListener("submit", (e) => {
    e.preventDefault();
    askAssistantQuestion($("assistantInput").value);
  });

  // Modals
  $("openShareModalBtn").addEventListener("click", () => {
    $("shareModal").hidden = false;
  });
  $("apiStatusPill")?.addEventListener("click", openBackendSettingsModal);
  $("openServerSettingsFromAuthBtn")?.addEventListener("click", openBackendSettingsModal);

  $("testBackendBtn")?.addEventListener("click", async () => {
    const check = validateBackendUrlInput($("backendUrlInput").value);
    if (!check.ok) {
      $("backendConfigStatus").textContent = check.error;
      $("backendConfigStatus").className = "message error";
      return;
    }
    $("testBackendBtn").disabled = true;
    $("backendConfigStatus").textContent = "Testing connection to /api/health…";
    $("backendConfigStatus").className = "message";
    try {
      const d = await testBackendHealthUrl(check.url);
      $("backendConfigStatus").textContent = `Connection OK (${d.ai_configured ? "AI ready" : "Standard mode"}). Click Save to apply.`;
      $("backendConfigStatus").className = "message success";
    } catch (err) {
      $("backendConfigStatus").textContent = err.message;
      $("backendConfigStatus").className = "message error";
    } finally {
      $("testBackendBtn").disabled = false;
    }
  });

  $("backendConfigForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const check = validateBackendUrlInput($("backendUrlInput").value);
    if (!check.ok) {
      $("backendConfigStatus").textContent = check.error;
      $("backendConfigStatus").className = "message error";
      return;
    }
    $("saveBackendBtn").disabled = true;
    $("backendConfigStatus").textContent = "Validating /api/health & saving…";
    $("backendConfigStatus").className = "message";
    try {
      const d = await testBackendHealthUrl(check.url);
      localStorage.setItem("actionlens_api_base", check.url);
      API_BASE = check.url;
      updateAuthServerDisplay();
      $("backendConfigStatus").textContent = `Saved & connected (${d.ai_configured ? "AI ready" : "Standard mode"}).`;
      $("backendConfigStatus").className = "message success";
      if ($("loginMessage")) $("loginMessage").textContent = "";
      if ($("signupMessage")) $("signupMessage").textContent = "";
      await Promise.all([checkHealth(), checkAuthSession(), loadSamples()]);
      if (state.user && state.view === "dashboard") {
        await refreshWorkspace();
      }
      showToast("Backend server URL saved.");
      setTimeout(() => { $("backendModal").hidden = true; }, 550);
    } catch (err) {
      $("backendConfigStatus").textContent = err.message;
      $("backendConfigStatus").className = "message error";
    } finally {
      $("saveBackendBtn").disabled = false;
    }
  });

  $("resetBackendUrlBtn")?.addEventListener("click", async () => {
    localStorage.removeItem("actionlens_api_base");
    API_BASE = resolveInitialApiBase();
    $("backendUrlInput").value = API_BASE;
    updateAuthServerDisplay();
    $("backendConfigStatus").textContent = API_BASE
      ? `Reset to default (${API_BASE}).`
      : "Cleared saved URL. Enter an HTTPS backend URL.";
    $("backendConfigStatus").className = "message";
    await Promise.all([checkHealth(), checkAuthSession()]);
    if (state.user && state.view === "dashboard") {
      await refreshWorkspace();
    }
  });
  $("installPwaBtn").addEventListener("click", async () => {
    if (!state.deferredInstallPrompt) return;
    state.deferredInstallPrompt.prompt();
    await state.deferredInstallPrompt.userChoice;
    state.deferredInstallPrompt = null;
    $("installPwaBtn").hidden = true;
  });
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $(btn.dataset.closeModal).hidden = true;
    });
  });
  document.querySelectorAll(".modal-overlay").forEach((overlay) => {
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) overlay.hidden = true;
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      document.querySelectorAll(".modal-overlay").forEach((m) => (m.hidden = true));
      closeSidebar();
    }
  });
}

const processedImports = new Set();

async function handleDesktopImport(importId) {
  if (processedImports.has(importId)) return;
  processedImports.add(importId);

  openDashboard("results");
  $("docCategoryBadge").hidden = true;
  if ($("docSourceBadge")) $("docSourceBadge").hidden = true;
  $("docModeBadge").hidden = true;

  $("resultDocTitle").textContent = "Importing content…";
  $("resultDocMeta").textContent = "Step 1 of 3 · Validating import token and preparing content…";
  $("docSummary").textContent = "ActionLens is importing your content and starting AI analysis.";
  $("notice").textContent = "Importing content…";
  setMessage("Importing content into ActionLens…");

  const stageTimer1 = setTimeout(() => {
    if ($("resultDocTitle").textContent === "Importing content…") {
      $("resultDocTitle").textContent = "AI analyzing…";
      $("resultDocMeta").textContent = "Step 2 of 3 · Extracting deadlines, eligibility, requirements & action tasks…";
      $("notice").textContent = "AI is analyzing the content and preparing structured results…";
      setMessage("AI analyzing…");
    }
  }, 650);

  const stageTimer2 = setTimeout(() => {
    if ($("resultDocTitle").textContent === "AI analyzing…") {
      $("resultDocMeta").textContent = "Step 3 of 3 · Verifying evidence quotes and saving to SQLite…";
      $("notice").textContent = "Verifying evidence quotes against the original content…";
      setMessage("Verifying evidence…");
    }
  }, 2400);

  try {
    const doc = await apiFetch(`/api/desktop/import/${encodeURIComponent(importId)}/analyze`, {
      method: "POST",
    });
    clearTimeout(stageTimer1);
    clearTimeout(stageTimer2);

    renderActiveDocument(doc);
    await Promise.all([loadStats(), loadDocuments(), loadTasks()]);
    setMessage("Analysis completed and saved to SQLite.", "success");
    showToast(`Analysis completed — “${doc.title || doc.filename}”`);

    // Replace ?import= with ?doc= so refreshing reloads the saved analysis cleanly
    const nextUrl = `${window.location.pathname}?view=dashboard&doc=${encodeURIComponent(doc.document_id)}`;
    window.history.replaceState({}, "", nextUrl);
  } catch (err) {
    clearTimeout(stageTimer1);
    clearTimeout(stageTimer2);
    const msg = err.message || "Could not analyze imported content.";
    $("resultDocTitle").textContent = "Import could not be completed";
    $("resultDocMeta").textContent = msg;
    $("docSummary").textContent = msg;
    $("notice").textContent = "Ensure the ActionLens backend is running and re-send the content if this import link expired.";
    setMessage(msg, "error");
    showToast(msg, true);
  }
}

async function handleNativeMobileShare(payload) {
  if (!payload) return;
  if (!state.user && API_BASE) {
    state.pendingSharePayload = payload;
    openLanding();
    openAuthModal("login", "Sign in or create an account to analyze your shared content.");
    return;
  }
  openDashboard("results");
  if (!API_BASE) {
    $("resultDocTitle").textContent = "Backend URL required";
    $("resultDocMeta").textContent = "Tap the status pill at the top to set your HTTPS ActionLens backend URL, then share again.";
    $("backendModal").hidden = false;
    return;
  }

  $("resultDocTitle").textContent = "Importing shared content…";
  $("resultDocMeta").textContent = "Sending to ActionLens backend and starting Gemini analysis…";
  $("docSummary").textContent = "ActionLens is analyzing the content shared from Android.";
  setMessage("Analyzing shared content…");

  try {
    let doc;
    if (payload.type === "pdf" && payload.base64) {
      const binary = atob(payload.base64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const blob = new Blob([bytes], { type: "application/pdf" });
      doc = await uploadPdfWithProgress(blob, payload.filename || "Shared.pdf", (pct) => {
        setMessage(pct < 100 ? `Uploading shared PDF… ${pct}%` : "Running AI analysis…");
      });
    } else {
      const combined = [payload.title, payload.text, payload.url].filter((x) => x && String(x).trim()).join("\n\n");
      if (!combined) throw new Error("No readable text or PDF found in share.");
      doc = await apiFetch("/api/analyze/text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: combined,
          filename: payload.title || "Shared to ActionLens",
          source_url: payload.url || null,
        }),
      });
    }
    renderActiveDocument(doc);
    await Promise.all([loadStats(), loadDocuments(), loadTasks()]);
    setMessage("Analysis completed and saved.", "success");
    showToast(`Analyzed “${doc.title || doc.filename}”`);
  } catch (err) {
    $("resultDocTitle").textContent = "Share analysis failed";
    $("resultDocMeta").textContent = err.message;
    $("docSummary").textContent = err.message;
    setMessage(err.message, "error");
    showToast(err.message, true);
  }
}

window.addEventListener("actionlens-native-share", (e) => {
  handleNativeMobileShare(e.detail);
});

/* ==================== LANDING SCROLL REVEAL ==================== */
function setupLandingAnimations() {
  const targets = document.querySelectorAll(".cat-card, .feature-card, .step-card, .cta-banner");
  if (!targets.length) return;

  targets.forEach((el, idx) => {
    el.classList.add("reveal");
    el.style.transitionDelay = `${(idx % 6) * 55}ms`;
  });

  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    targets.forEach((el) => el.classList.add("is-visible"));
    return;
  }

  if (!("IntersectionObserver" in window)) {
    targets.forEach((el) => el.classList.add("is-visible"));
    return;
  }

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.12, rootMargin: "0px 0px -30px 0px" }
  );

  document.querySelectorAll(".reveal").forEach((el) => observer.observe(el));
}

/* ==================== BOOT ==================== */
async function init() {
  bindEvents();
  setupPwa();
  setupLandingAnimations();

  const params = new URLSearchParams(window.location.search);
  const hash = window.location.hash.replace("#", "").toLowerCase();
  const dashboardHashes = new Set(["overview", "analyze", "upload", "results", "checklist", "documents", "assistant"]);

  await Promise.all([loadSamples(), checkAuthSession()]);

  if (window.__ACTIONLENS_PENDING_SHARE__) {
    const pending = window.__ACTIONLENS_PENDING_SHARE__;
    window.__ACTIONLENS_PENDING_SHARE__ = null;
    await handleNativeMobileShare(pending);
    return;
  }

  if (isCapacitorNative() && !API_BASE && !params.get("import")) {
    $("backendModal").hidden = false;
    showToast("Set your HTTPS backend URL to sign in and connect.", true);
    return;
  }

  const shareStatus = params.get("share");
  if (shareStatus === "empty") {
    if (state.user) openDashboard("analyze");
    else openLanding();
    showToast("No readable text or PDF was received in that share.", true);
    window.history.replaceState({}, "", window.location.pathname);
    return;
  }
  if (shareStatus === "too_large") {
    if (state.user) openDashboard("analyze");
    else openLanding();
    showToast("Shared content exceeded the maximum 200,000 character limit.", true);
    window.history.replaceState({}, "", window.location.pathname);
    return;
  }

  const importId = params.get("import");
  if (importId) {
    if (!state.user) {
      state.pendingImportId = importId;
      openLanding();
      openAuthModal("login", "Sign in or create an account to analyze and save your imported content.");
      return;
    }
    await handleDesktopImport(importId);
  } else if (params.get("doc")) {
    const docId = params.get("doc");
    if (!state.user) {
      state.pendingDocId = docId;
      openLanding();
      openAuthModal("login", "Please sign in to view this saved document.");
      return;
    }
    openDashboard("results");
    await openSavedDocument(docId, "results");
  } else if (params.get("view") === "dashboard" || dashboardHashes.has(hash)) {
    const mapped = hash === "upload" ? "analyze" : (dashboardHashes.has(hash) ? hash : "overview");
    openDashboard(mapped);
  } else {
    openLanding();
    checkHealth();
  }
}

init();
