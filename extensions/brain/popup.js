const HOST_NAME = "com.obsidian_wiki.brain_fill";

const tabCapture = document.querySelector("#tabCapture");
const tabFill = document.querySelector("#tabFill");
const paneCapture = document.querySelector("#paneCapture");
const paneFill = document.querySelector("#paneFill");
const lede = document.querySelector("#lede");
const fillButton = document.querySelector("#fill");
const engineSelect = document.querySelector("#engine");
const vaultSelect = document.querySelector("#vault");
const vaultStatus = document.querySelector("#vaultStatus");
const resultsList = document.querySelector("#results");

const folderStatus = document.querySelector("#folderStatus");
const chooseFolder = document.querySelector("#chooseFolder");
const captureButton = document.querySelector("#capture");
const pathHelpButton = document.querySelector("#pathHelp");
const pathPanel = document.querySelector("#pathPanel");
const pathCommand = document.querySelector("#pathCommand");
const copyStatus = document.querySelector("#copyStatus");
const noteField = document.querySelector("#note");
const destSelect = document.querySelector("#dest");
const folderCard = document.querySelector("#folderCard");
const accountStatus = document.querySelector("#accountStatus");
const signOutButton = document.querySelector("#signOut");
const signInForm = document.querySelector("#signIn");
const codeField = document.querySelector("#code");
const getCodeButton = document.querySelector("#getCode");
const statusLine = document.querySelector("#status");
const rawPathCommand = "awk -F= '/^OBSIDIAN_VAULT_PATH=/{print $2 \"/_raw\"; exit}' \"$(git rev-parse --show-toplevel)/.env\"";

let rawDirectoryHandle;

pathCommand.textContent = rawPathCommand;
init();

chooseFolder.addEventListener("click", async () => {
  setBusy(true);
  try {
    if (!("showDirectoryPicker" in window)) {
      throw new Error("This Chrome build does not expose the File System Access API to extension popups.");
    }

    rawDirectoryHandle = await window.showDirectoryPicker({
      id: "obsidian-wiki-raw",
      mode: "readwrite",
      startIn: "documents"
    });

    await saveRawHandle(rawDirectoryHandle);
    await ensureWritable(rawDirectoryHandle);
    setFolderStatus(rawDirectoryHandle.name);
    setStatus("Selected. Captures will now write markdown files into this folder.", "success");
  } catch (error) {
    if (error.name !== "AbortError") {
      setStatus(error.message, "error");
    }
  } finally {
    setBusy(false);
  }
});

pathHelpButton.addEventListener("click", async () => {
  pathPanel.hidden = !pathPanel.hidden;
  if (pathPanel.hidden) {
    return;
  }

  try {
    await navigator.clipboard.writeText(rawPathCommand);
    copyStatus.textContent = "Copied";
  } catch {
    copyStatus.textContent = "Copy manually";
  }
});

captureButton.addEventListener("click", async () => {
  setBusy(true);
  try {
    const dest = destSelect.value;
    if (!dest) {
      rawDirectoryHandle = rawDirectoryHandle || await loadRawHandle();
      if (!rawDirectoryHandle) {
        setStatus("Choose vault/_raw first.", "error");
        return;
      }
      // Must run while the click still counts as a user gesture.
      await ensureWritable(rawDirectoryHandle);
    }

    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id) {
      throw new Error("No active tab found.");
    }

    if (tab.url?.startsWith("chrome://") || tab.url?.startsWith("chrome-extension://")) {
      throw new Error("Chrome blocks content capture on internal browser pages.");
    }

    const [{ result: page }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: extractPage
    });

    const filename = buildFilename(page.title || tab.title || "web-capture");
    const markdown = buildMarkdown(page, noteField.value);
    const size = `${page.text.length.toLocaleString()} characters${page.truncated ? " (page was longer, cut here)" : ""}`;
    const saved = dest && await saveToHub(dest, filename, markdown);
    const savedFilename = saved ? saved.path : await writeMarkdown(rawDirectoryHandle, filename, markdown);

    // The context menu follows whatever destination last worked here.
    await chrome.storage.local.set({ dest });
    noteField.value = "";
    if (saved) {
      setStatus(`Saved to cloud vault “${saved.vaultName}” · ${size}. `, "success");
      const link = document.createElement("a");
      link.href = saved.url;
      link.target = "_blank";
      link.textContent = "Open note ↗";
      statusLine.append(link);
    } else {
      setStatus(`Saved to local folder: ${savedFilename} · ${size}`, "success");
    }
  } catch (error) {
    setStatus(error.message, "error");
    if (/sign in again/i.test(error.message)) showAccount();
  } finally {
    setBusy(false);
  }
});

// ── Account ──────────────────────────────────────────────────────────────

function showAccount(hub, preferred = "") {
  accountStatus.textContent = hub
    ? `Signed in · ${hub.vaults.length} vault${hub.vaults.length === 1 ? "" : "s"}`
    : "Optional. Save captures to your hosted wiki.";
  signInForm.hidden = Boolean(hub);
  signOutButton.hidden = !hub;

  destSelect.replaceChildren(new Option("Local _raw folder", ""));
  hub?.vaults.forEach((vault) => destSelect.append(new Option(vault.name, vault.id)));
  destSelect.value = preferred;
  if (destSelect.selectedIndex < 0) destSelect.value = "";
  folderCard.hidden = Boolean(destSelect.value);
}

async function loadAccount() {
  const { hub, dest } = await chrome.storage.local.get(["hub", "dest"]);
  showAccount(hub, dest);
  if (!hub) {
    // Expired or revoked while a hosted vault was selected: say so before captures go local.
    if (dest) {
      await chrome.storage.local.set({ dest: "" });
      setStatus("Signed out of Obsidian Wiki. Sign in again, or capture to a local folder.", "error");
    }
    return;
  }
  try {
    const vaults = await hubRequest("/api/sync/vaults", { token: hub.token });
    const fresh = { ...hub, vaults };
    await chrome.storage.local.set({ hub: fresh });
    showAccount(fresh, dest);
    if (dest && !vaults.some((vault) => vault.id === dest)) {
      await chrome.storage.local.set({ dest: "" });
      setStatus("That hosted vault is no longer shared with this browser. Pick another.", "error");
    }
  } catch (error) {
    setStatus(error.message, "error");
    const stored = await chrome.storage.local.get("hub");
    if (!stored.hub) showAccount();
  }
}

destSelect.addEventListener("change", () => {
  folderCard.hidden = Boolean(destSelect.value);
  pathPanel.hidden = true;
  chrome.storage.local.set({ dest: destSelect.value });
});

// Opening a tab closes the popup, so the code field stays visible while signed out.
// Asked for only when someone signs in; must be the first await of a click.
async function allowHub() {
  if (!await chrome.permissions.request({ origins: [`${HUB}/*`] })) {
    throw new Error("Allow access to Obsidian Wiki to sign in.");
  }
}

getCodeButton.addEventListener("click", async () => {
  try {
    await allowHub();
  } catch (error) {
    setStatus(error.message, "error");
    return;
  }
  chrome.tabs.create({ url: `${HUB}/app#/link?name=Chrome%20extension` });
});

signInForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  setBusy(true);
  try {
    await allowHub();
    const hub = await hubSignIn(codeField.value.trim());
    codeField.value = "";
    showAccount(hub, hub.vaults[0]?.id);
    loadVaults((await chrome.storage.local.get("vault")).vault);
    setStatus("Signed in. Captures now go to your hosted wiki.", "success");
  } catch (error) {
    setStatus(error.message, "error");
  } finally {
    setBusy(false);
  }
});

signOutButton.addEventListener("click", async () => {
  await chrome.storage.local.remove(["hub", "dest"]);
  showAccount();
  loadVaults((await chrome.storage.local.get("vault")).vault);
  setStatus("Signed out. To revoke access too, remove the device under Connect an agent on the wiki.", "success");
});

loadAccount();

async function init() {
  try {
    rawDirectoryHandle = await loadRawHandle();
    if (rawDirectoryHandle) {
      setFolderStatus(rawDirectoryHandle.name);
      return;
    }
  } catch {
    rawDirectoryHandle = undefined;
  }

  setFolderStatus("No _raw folder selected");
}

async function ensureWritable(directoryHandle) {
  const options = { mode: "readwrite" };
  if (await directoryHandle.queryPermission(options) === "granted") {
    return;
  }

  if (await directoryHandle.requestPermission(options) !== "granted") {
    throw new Error("Write permission was not granted for the selected folder.");
  }
}

function setFolderStatus(text) {
  folderStatus.textContent = text;
}

function setStatus(message, tone) {
  statusLine.textContent = message;
  if (tone) {
    statusLine.dataset.tone = tone;
  } else {
    delete statusLine.dataset.tone;
  }
}

function setBusy(isBusy) {
  chooseFolder.disabled = isBusy;
  captureButton.disabled = isBusy;
  fillButton.disabled = isBusy;
  signInForm.querySelector("button[type=submit]").disabled = isBusy;
  signOutButton.disabled = isBusy;
}

// ── Tabs ─────────────────────────────────────────────────────────────────

const LEDES = {
  capture: "Turn this page into raw memory.",
  fill: "Answer this page's form from memory.",
};

function selectTab(mode) {
  const capturing = mode === "capture";
  tabCapture.classList.toggle("is-active", capturing);
  tabFill.classList.toggle("is-active", !capturing);
  tabCapture.setAttribute("aria-selected", String(capturing));
  tabFill.setAttribute("aria-selected", String(!capturing));
  paneCapture.hidden = !capturing;
  paneFill.hidden = capturing;
  lede.textContent = LEDES[mode];
  setStatus("");
  chrome.storage?.local.set({ mode });
}

tabCapture.addEventListener("click", () => selectTab("capture"));
tabFill.addEventListener("click", async () => {
  selectTab("fill");
  if (await chrome.permissions?.request({ permissions: ["nativeMessaging"] })) {
    const { vault } = await chrome.storage.local.get("vault");
    loadVaults(vault);
  }
});

chrome.storage?.local.get(["mode", "engine", "vault"]).then(({ mode, engine, vault }) => {
  if (engine) engineSelect.value = engine;
  if (mode === "fill") selectTab("fill");
  loadVaults(vault);
});

engineSelect.addEventListener("change", () => {
  chrome.storage?.local.set({ engine: engineSelect.value });
});

// ── Vault picker ─────────────────────────────────────────────────────────

vaultSelect.addEventListener("change", () => {
  chrome.storage?.local.set({ vault: vaultSelect.value });
  describeVault();
});

/**
 * Ask the host which vaults exist and offer them as targets.
 *
 * A host that is missing entirely stays silent — it may simply not be
 * installed, and pressing Fill surfaces that with its install instructions.
 * A host that answers but rejects the request is different: it is a staged
 * copy older than this popup, which otherwise looks identical to "you only
 * have one vault" and hides the picker for no visible reason.
 */
async function loadVaults(preferred) {
  let vaults;
  try {
    const response = await chrome.runtime.sendNativeMessage(HOST_NAME, { type: "vaults" });
    vaults = response?.ok ? response.vaults : undefined;
    if (!response?.ok) {
      setStatus("Vault list unavailable — re-run host/install.sh, then ⌘Q and reopen Chrome.", "error");
    }
  } catch {
    vaults = undefined;
  }

  const { hub } = await chrome.storage.local.get("hub");
  if (!vaults?.length && !hub?.vaults.length) {
    describeVault();
    return;
  }

  vaultSelect.replaceChildren();
  (vaults || [{ name: "", label: "Default vault", path: "", exists: true }]).forEach((entry) => {
    const option = document.createElement("option");
    option.value = entry.name || "";
    option.textContent = entry.exists ? entry.label : `${entry.label} (missing)`;
    option.dataset.path = entry.path || "";
    option.disabled = !entry.exists;
    vaultSelect.append(option);
  });
  // Hosted vaults: the helper still writes the answers, from pages fetched here.
  hub?.vaults.forEach((vault) => {
    const option = new Option(`${vault.name} (hosted)`, `hub:${vault.id}`);
    option.dataset.name = vault.name;
    option.dataset.path = `Hosted at ${new URL(HUB).host}`;
    vaultSelect.append(option);
  });

  // A remembered vault that has since been deleted must not silently redirect
  // the answer to whatever vault happens to be first in the list.
  const options = Array.from(vaultSelect.options);
  const match = options.find((option) => option.value === (preferred || "") && !option.disabled);
  // No helper, or no local vault configured: only a hosted vault can answer.
  const local = vaults?.some((entry) => entry.exists);
  const hosted = options.find((option) => option.value.startsWith("hub:"));
  vaultSelect.value = match && (match.value || local || !hosted) ? match.value : (!local && hosted ? hosted.value : "");
  if (preferred && !match) {
    setStatus(`That vault is gone — using ${vaultSelect.selectedOptions[0]?.textContent || "the default"}.`, "error");
    chrome.storage?.local.set({ vault: vaultSelect.value });
  }
  describeVault();
}

function describeVault() {
  const option = vaultSelect.selectedOptions[0];
  vaultStatus.textContent = option?.dataset.path || "Whatever ~/.obsidian-wiki/config points at.";
}

// ── Fill ─────────────────────────────────────────────────────────────────

fillButton.addEventListener("click", async () => {
  setBusy(true);
  resultsList.replaceChildren();

  try {
    if (!await chrome.permissions.request({ permissions: ["nativeMessaging"] })) {
      throw new Error("Fill needs permission to talk to its helper on this computer.");
    }
    const tab = await activeTab();

    setStatus("Reading the form…");
    const [{ result: form }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: extractFormSchema,
    });

    if (!form?.fields?.length) {
      throw new Error("No fillable fields found on this page.");
    }

    const hubVault = vaultSelect.value.startsWith("hub:") ? vaultSelect.value.slice(4) : "";
    const vaultName = hubVault ? vaultSelect.selectedOptions[0].dataset.name : vaultSelect.value;
    const vaultLabel = vaultName ? `the ${vaultName} vault` : "your vault";
    setStatus(`Found ${form.fields.length} fields. Asking ${vaultLabel}…`);
    const request = { type: "fill", engine: engineSelect.value, vault: vaultName, form };
    if (hubVault) Object.assign(request, await hostedPages(form, hubVault));
    const response = await chrome.runtime.sendNativeMessage(HOST_NAME, request);

    if (!response?.ok) {
      throw new Error(response?.error || "The native host returned no answer.");
    }

    const fills = response.fills || [];
    const hint = response.hint ? `\n\n${response.hint}` : "";
    if (!fills.length) {
      // "Found nothing" and "found plenty, none of it answered these fields"
      // call for completely different responses, so never merge the two.
      const pages = response.meta?.pages_included ?? 0;
      setStatus(
        (pages
          ? `Read ${pages} pages, but none of them answer these fields.`
          : response.note || "Nothing in your vault matched this form.") + hint,
        "error",
      );
      return;
    }

    await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: applyFills,
      args: [fills],
    });

    renderResults(fills, form);
    setStatus(
      `Filled ${fills.length} of ${form.fields.length}. Review before submitting.${hint}`,
      "success",
    );
  } catch (error) {
    setStatus(describeFillError(error), "error");
  } finally {
    setBusy(false);
  }
});

/**
 * Search a hosted vault the way the helper searches a local one: the helper
 * names the searches, the hub's recall runs them, and the helper gets the pages.
 */
async function hostedPages(form, vault) {
  const { hub } = await chrome.storage.local.get("hub");
  if (!hub) throw new Error("Signed out of Obsidian Wiki. Sign in again to answer from a hosted vault.");
  const plan = await chrome.runtime.sendNativeMessage(HOST_NAME, { type: "searches", form });
  // An older helper ignores the pages and answers from the local vault instead.
  if (!plan?.ok) throw new Error("This helper is too old for hosted vaults. Re-run host/install.sh, then ⌘Q and reopen Chrome.");
  const ask = (path) => hubRequest(path, { token: hub.token, vault });
  // Search skips _meta/, so the profile (who is filling in the form) is read by path.
  const [profile, ...results] = await Promise.all([
    ask("/api/sync/note?path=_meta/profile.md").catch(() => null),
    ...plan.searches.map((query) => ask(`/api/sync/recall?q=${encodeURIComponent(query)}`)),
  ]);
  const pages = profile?.content ? { "_meta/profile.md": profile.content } : {};
  const rankings = results.map((hits) => hits.map((hit) => {
    pages[hit.path] = hit.content;
    return hit.path;
  }));
  return { rankings, pages };
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id) throw new Error("No active tab found.");
  if (/^(chrome|edge|about|chrome-extension):/.test(tab.url || "")) {
    throw new Error("Chrome blocks scripting on internal browser pages.");
  }
  if (/^https:\/\/(chromewebstore\.google\.com|chrome\.google\.com\/webstore)/.test(tab.url || "")) {
    throw new Error("Chrome doesn't let extensions read or fill the Chrome Web Store. Open another page and try again.");
  }
  return tab;
}

function describeFillError(error) {
  // Chrome's two native-messaging failures need opposite fixes and its wording
  // does not make that obvious: "not found" means the host was never
  // registered, while "exited" means it launched and then died.
  const message = error.message || String(error);
  if (/host not found|host is forbidden/i.test(message)) {
    return `${message}\n\nRun host/install.sh, then fully quit and reopen Chrome.`;
  }
  if (/exited|disconnected|native/i.test(message)) {
    return `${message}\n\nCheck ~/.obsidian-wiki/brain-fill.log`;
  }
  return message;
}

function renderResults(fills, form) {
  const labels = new Map(form.fields.map((field) => [field.id, field.label || field.id]));

  fills.forEach((fill) => {
    const item = document.createElement("li");
    item.dataset.confident = String((fill.confidence ?? 0) >= 0.7);

    const label = document.createElement("p");
    label.className = "result-label";
    label.textContent = labels.get(fill.id) || fill.id;

    const value = document.createElement("p");
    value.className = "result-value";
    value.textContent = String(fill.value).slice(0, 200);

    const meta = document.createElement("p");
    meta.className = "result-meta";
    meta.textContent = `${fill.draft ? "draft, check it · " : ""}${Math.round((fill.confidence ?? 0) * 100)}% · ${fill.source || "vault"}`;

    item.append(label, value, meta);
    resultsList.append(item);
  });
}

async function saveRawHandle(handle) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const transaction = db.transaction(STORE_NAME, "readwrite");
    transaction.objectStore(STORE_NAME).put(handle, RAW_HANDLE_KEY);
    transaction.oncomplete = () => {
      db.close();
      resolve();
    };
    transaction.onerror = () => reject(transaction.error);
  });
}

// ── Injected into the page by chrome.scripting ──
// Functions injected into the page by popup.js via chrome.scripting.
// They are self-contained on purpose: executeScript serialises the function
// body, so nothing outside these bodies is in scope at run time.

/**
 * Build a schema of the page's fillable fields, one entry per question.
 *
 * Real forms ship inputs with no id, no name, and a label that is only a
 * sibling <div>, so each control is tagged with data-ow-field: applyFills finds
 * the same element after the model round trip without re-deriving anything.
 * A radio group is one field — the question is its label, its options' labels
 * are its options — and every radio in it also carries data-ow-option.
 */
function extractFormSchema() {
  const isVisible = (element) => {
    const style = window.getComputedStyle(element);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  // Styled forms often hide the real radio or checkbox and draw its label.
  const isShown = (element) => isVisible(element)
    || Array.from(element.labels || []).some(isVisible);

  // Generic control text that tells you nothing about what is being asked.
  // Google Forms puts aria-label="Your answer" on every paragraph field while
  // the real question lives behind aria-labelledby, so an aria-label has to
  // earn its place rather than win by being checked first.
  const GENERIC = /^(your answer|answer|response|text|input|value|field|untitled)$/i;
  const clean = (text) => (text || "").replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").trim();
  const meaningful = (text) => (text && !GENERIC.test(clean(text)) ? clean(text) : "");
  const firstLine = (node) => clean((node.innerText || "").trim().split("\n")[0]).slice(0, 200);

  // A label's text without the controls inside it: a <label> wrapping a
  // <select> otherwise reads as the label plus every option.
  const ownText = (node) => {
    const copy = node.cloneNode(true);
    copy.querySelectorAll("select, textarea, input").forEach((child) => child.remove());
    return clean(copy.textContent);
  };

  const ariaText = (element) => {
    const labelledBy = (element.getAttribute("aria-labelledby") || "")
      .split(/\s+/)
      .map((id) => document.getElementById(id)?.innerText || "")
      .join(" ");
    return meaningful(labelledBy) || meaningful(element.getAttribute("aria-label"));
  };

  const labelFor = (element) => {
    // Ordered most to least reliable.
    if (element.id) {
      const explicit = document.querySelector(`label[for="${CSS.escape(element.id)}"]`);
      const text = explicit && meaningful(ownText(explicit));
      if (text) return text;
    }

    // Before a wrapping label: aria points at real page text.
    const aria = ariaText(element);
    if (aria) return aria;

    const wrapping = element.closest("label");
    if (wrapping && ownText(wrapping)) return ownText(wrapping);

    // Walk up looking for a container that holds exactly this control, and
    // take its first line — that is nearly always the label in div-soup forms.
    let node = element.parentElement;
    for (let depth = 0; node && depth < 4; depth += 1, node = node.parentElement) {
      if (node.querySelectorAll("input, select, textarea, [contenteditable]").length !== 1) {
        break;
      }
      const text = firstLine(node);
      if (text) return text;
    }

    return meaningful(element.getAttribute("placeholder"))
      || element.getAttribute("name")
      || "";
  };

  // The question a group of radios or checkboxes answers: the fieldset legend,
  // an ARIA group label, or the first line of the nearest container holding
  // the whole group that is not itself one of the options.
  const questionFor = (members, options) => {
    const first = members[0];
    const legend = first.closest("fieldset")?.querySelector("legend");
    if (legend && clean(legend.innerText)) return clean(legend.innerText);

    const group = first.closest("[role='radiogroup'], [role='group']");
    const aria = group && ariaText(group);
    if (aria) return aria;

    let node = first.parentElement;
    while (node && !members.every((member) => node.contains(member))) node = node.parentElement;
    const optionSet = new Set(options.map((option) => option.toLowerCase()));
    for (let depth = 0; node && node !== document.body && depth < 3; depth += 1, node = node.parentElement) {
      const text = firstLine(node);
      if (text && !optionSet.has(text.toLowerCase())) return text;
    }
    return "";
  };

  document.querySelectorAll("[data-ow-field]").forEach((node) => {
    delete node.dataset.owField;
    delete node.dataset.owOption;
  });

  const skipTypes = new Set([
    "hidden", "submit", "button", "reset", "image", "file", "range", "color",
    "password",
  ]);
  const selector = "input, select, textarea, [contenteditable]:not([contenteditable='false']), [role='radiogroup']";
  const fields = [];
  const doneGroups = new Set();

  document.querySelectorAll(selector).forEach((element, index) => {
    const id = `f${index}`;
    const tag = element.tagName.toLowerCase();

    // ARIA radio groups (Google Forms) have no inputs to fill.
    if (element.getAttribute("role") === "radiogroup") {
      // Google's groups hold a hidden input for the value; real radios inside
      // are handled as inputs instead.
      if (element.querySelector("input[type='radio']") || !isVisible(element)) return;
      const radios = Array.from(element.querySelectorAll("[role='radio']"));
      const options = radios.map((radio) => meaningful(radio.getAttribute("aria-label"))
        || clean(radio.dataset.value) || clean(radio.innerText));
      if (!radios.length) return;
      radios.forEach((radio, at) => {
        radio.dataset.owField = id;
        radio.dataset.owOption = options[at];
      });
      fields.push({
        id,
        label: ariaText(element) || questionFor(radios, options),
        type: "radio",
        options,
        required: element.getAttribute("aria-required") === "true",
      });
      return;
    }

    let type = tag === "input" ? (element.type || "text").toLowerCase() : tag;
    if (element.isContentEditable) type = "textarea";

    if (skipTypes.has(type)) return;
    if (element.disabled || element.readOnly) return;
    if (!isShown(element)) return;

    const field = {
      id,
      label: labelFor(element),
      type: type === "select-one" || type === "select" ? "select" : type,
      name: element.getAttribute("name") || "",
      placeholder: element.getAttribute("placeholder") || "",
      required: element.required === true,
    };

    if (type === "radio" || type === "checkbox") {
      const members = element.name
        ? Array.from(document.querySelectorAll(`input[type="${type}"][name="${CSS.escape(element.name)}"]`))
          .filter((member) => member.form === element.form && !member.disabled && isShown(member))
        : [element];
      const options = members.map(labelFor);

      if (type === "radio") {
        // The group's first radio stands for the whole group.
        if (doneGroups.has(members[0])) return;
        doneGroups.add(members[0]);
        members.forEach((member, at) => {
          member.dataset.owField = id;
          member.dataset.owOption = options[at];
        });
        field.label = questionFor(members, options) || element.name || "";
        field.options = options.filter(Boolean);
        fields.push(field);
        return;
      }

      // One checkbox of several: the option alone ("AI") says nothing.
      if (members.length > 1) {
        const question = questionFor(members, options);
        if (question) field.label = `${question}: ${field.label}`;
      }
    }

    if (tag === "select") {
      field.options = Array.from(element.options)
        .filter((option) => option.value.trim() && !option.disabled)
        .map((option) => option.text.trim())
        .filter((text) => text && !/^(select|choose|please|--)/i.test(text));
    }

    const maxLength = Number(element.getAttribute("maxlength"));
    if (Number.isFinite(maxLength) && maxLength > 0) field.maxLength = maxLength;

    element.dataset.owField = id;
    fields.push(field);
  });

  const heading = document.querySelector("h1, h2")?.innerText.trim() || "";

  return { url: location.href, title: document.title, heading, fields };
}

/**
 * Write values back, then outline what changed.
 *
 * Assigning `.value` directly is invisible to React/Vue, which track state in
 * their own store and only observe events. Going through the prototype's
 * native setter and then dispatching input+change makes the framework see a
 * genuine user edit. Radios and checkboxes are clicked, which fires the real
 * events and never touches their submitted value.
 */
function applyFills(fills) {
  const applied = [];

  const setNativeValue = (element, value) => {
    const prototype = element instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : element instanceof HTMLSelectElement
        ? HTMLSelectElement.prototype
        : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(prototype, "value")?.set;
    if (setter) setter.call(element, value);
    else element.value = value;
  };

  const isChecked = (element) => element.checked === true
    || element.getAttribute("aria-checked") === "true";

  fills.forEach((fill) => {
    const targets = Array.from(document.querySelectorAll(`[data-ow-field="${CSS.escape(String(fill.id))}"]`));
    let element = targets[0];
    if (!element) return;

    const tag = element.tagName.toLowerCase();
    const type = tag === "input" ? (element.type || "text").toLowerCase() : tag;

    if (element.dataset.owOption !== undefined) {
      // A radio group: check the option whose label matches.
      const wanted = String(fill.value).trim().toLowerCase();
      element = targets.find((target) => target.dataset.owOption.toLowerCase() === wanted);
      if (!element) return;
      if (!isChecked(element)) element.click();
    } else if (type === "checkbox") {
      if (element.checked !== Boolean(fill.value)) element.click();
    } else if (element.isContentEditable) {
      // Rich editors (ProseMirror, Draft, Quill) ignore textContent writes but
      // handle a real text insertion.
      element.focus();
      document.getSelection().selectAllChildren(element);
      if (!document.execCommand("insertText", false, String(fill.value))) {
        element.textContent = String(fill.value);
      }
    } else if (tag === "select") {
      const target = String(fill.value).trim().toLowerCase();
      const option = Array.from(element.options).find(
        (candidate) => candidate.text.trim().toLowerCase() === target
          || candidate.value.trim().toLowerCase() === target
      );
      if (!option) return;
      setNativeValue(element, option.value);
      element.dispatchEvent(new Event("input", { bubbles: true }));
      element.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      setNativeValue(element, String(fill.value));
      element.dispatchEvent(new Event("input", { bubbles: true }));
      element.dispatchEvent(new Event("change", { bubbles: true }));
    }

    // Low confidence gets a warmer outline so it is obvious what to re-read
    // before submitting. Nothing is ever submitted by this extension. A hidden
    // styled radio is outlined through its label.
    const marked = element.labels?.[0] || element;
    const confident = (fill.confidence ?? 0) >= 0.7;
    marked.style.outline = `2px solid ${confident ? "#2e6b48" : "#c08a2e"}`;
    marked.style.outlineOffset = "1px";
    if (fill.source) marked.title = `From ${fill.source} (confidence ${fill.confidence})`;

    applied.push(element);
  });

  applied[0]?.scrollIntoView({ behavior: "smooth", block: "center" });
  return applied.length;
}
