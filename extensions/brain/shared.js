// Shared by popup.js (via <script>) and background.js (via importScripts).

// Unchanged across the rename to Brain: this keys the saved _raw directory
// handle, so renaming it would orphan every existing install's folder pick.
const DB_NAME = "brain-vault-capture";
const STORE_NAME = "handles";
const RAW_HANDLE_KEY = "raw-folder";

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE_NAME);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function loadRawHandle() {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const transaction = db.transaction(STORE_NAME, "readonly");
    const request = transaction.objectStore(STORE_NAME).get(RAW_HANDLE_KEY);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    transaction.oncomplete = () => db.close();
  });
}

async function writeMarkdown(directoryHandle, filename, markdown) {
  const fileHandle = await getUniqueFileHandle(directoryHandle, filename);
  const writable = await fileHandle.createWritable();
  await writable.write(markdown);
  await writable.close();
  return fileHandle.name;
}

async function getUniqueFileHandle(directoryHandle, filename) {
  const extension = ".md";
  const basename = filename.endsWith(extension) ? filename.slice(0, -extension.length) : filename;

  for (let attempt = 0; attempt < 100; attempt += 1) {
    const candidate = attempt === 0 ? filename : `${basename}-${attempt + 1}${extension}`;
    try {
      await directoryHandle.getFileHandle(candidate);
    } catch (error) {
      if (error.name === "NotFoundError") {
        return directoryHandle.getFileHandle(candidate, { create: true });
      }

      throw error;
    }
  }

  return directoryHandle.getFileHandle(`${basename}-${Date.now()}${extension}`, { create: true });
}

function buildFilename(title) {
  const date = new Date().toISOString().slice(0, 10);
  const slug = title
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 72) || "web-capture";

  return `${date}-${slug}.md`;
}

function buildMarkdown(page, note) {
  const now = new Date().toISOString();
  const safeTitle = escapeYaml(page.title || "Untitled page");
  const cleanNote = note.trim();
  const selectedText = page.selection ? `\n## Selection\n\n${page.selection}\n` : "";
  const noteText = cleanNote ? `\n## Capture Note\n\n${cleanNote}\n` : "";
  const description = page.description ? `\n> ${page.description}\n` : "";
  const pageContent = page.selectionOnly ? "" : `\n## Page Content\n\n${page.text || "_No readable text was found on this page._"}\n`;

  return `---\ntitle: ${safeTitle}\ntags: [web-capture, raw-ingest]\nsources:\n  - ${page.url}\ncreated: ${now}\ncaptured: chrome-extension\n---\n\n# ${page.title || "Untitled page"}\n\n${description}\n- Source: ${page.url}\n- Captured: ${now}\n${noteText}${selectedText}${pageContent}`;
}

function escapeYaml(value) {
  return JSON.stringify(String(value));
}

function extractPage() {
  const selectorsToRemove = "script, style, noscript, svg, canvas, iframe, nav, footer, aside, form";
  const clone = document.body ? document.body.cloneNode(true) : document.documentElement.cloneNode(true);
  clone.querySelectorAll(selectorsToRemove).forEach((node) => node.remove());

  const article = clone.querySelector("article, main, [role='main']") || clone;
  const rawText = article.innerText || clone.innerText || document.body?.innerText || "";
  const text = rawText
    .replace(/\u00a0/g, " ")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim()
    .slice(0, 140000);

  const selection = String(window.getSelection?.() || "")
    .replace(/\n{3,}/g, "\n\n")
    .trim()
    .slice(0, 30000);

  const description = document.querySelector("meta[name='description'], meta[property='og:description']")
    ?.getAttribute("content")
    ?.trim() || "";

  return {
    title: document.title,
    url: location.href,
    description,
    selection,
    text
  };
}

// ── Hosted wiki ──────────────────────────────────────────────────────────
// Sign-in is the sync script's device flow: a one-time code from the web app
// is exchanged for a revocable token, kept in this browser profile only.

const HUB = "https://obsidian-wiki.prismor.dev";

async function hubRequest(path, { token, vault, body } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (vault) headers["X-Vault"] = vault;
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(HUB + path, {
    method: body ? "POST" : "GET",
    headers,
    body: body && JSON.stringify(body),
    credentials: "omit",
    redirect: "error",
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && token) {
    await chrome.storage.local.remove("hub");
    throw new Error("Sign-in expired or revoked. Sign in again.");
  }
  if (!response.ok) throw new Error(data.error || `Obsidian Wiki returned HTTP ${response.status}.`);
  return data;
}

async function hubSignIn(code) {
  const { token, vaults } = await hubRequest("/api/sync/login", { body: { code } });
  const hub = { token, vaults };
  await chrome.storage.local.set({ hub, dest: vaults[0]?.id || "" });
  return hub;
}

/** Create one new note under _raw/. The timestamp keeps same-day recaptures apart. */
async function saveToHub(vault, filename, markdown) {
  const { hub } = await chrome.storage.local.get("hub");
  if (!hub) throw new Error("Signed out of Obsidian Wiki. Open the extension and sign in again.");
  const time = new Date().toISOString().slice(11, 23).replace(/\D/g, "");
  const path = `_raw/${filename.replace(/\.md$/, "")}-${time}.md`;
  await hubRequest("/api/sync/note", { token: hub.token, vault, body: { path, content: markdown, base: null } });
  return path;
}
