importScripts("shared.js");

const MENU_PAGE = "brain-capture-page";
const MENU_SELECTION = "brain-capture-selection";

chrome.runtime.onInstalled.addListener(createContextMenus);
chrome.runtime.onStartup.addListener(createContextMenus);

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  try {
    if (!tab?.id || isBlockedUrl(tab.url)) {
      await showNeedsPopup("This page cannot be captured from the context menu.");
      return;
    }

    const { dest } = await chrome.storage.local.get("dest");
    const rawDirectoryHandle = dest ? undefined : await loadRawHandle();
    if (!dest && (!rawDirectoryHandle || !(await hasWritePermission(rawDirectoryHandle)))) {
      await showNeedsPopup("Open Obsidian Wiki and choose vault/_raw first.");
      return;
    }

    const page = info.menuItemId === MENU_SELECTION
      ? buildSelectionPage(info, tab)
      : await extractPageFromTab(tab.id);

    const filename = buildFilename(page.title || tab.title || "web-capture");
    const markdown = buildMarkdown(page, "");
    let message;
    if (dest) {
      const saved = await saveToHub(dest, filename, markdown);
      message = `Saved to cloud vault “${saved.vaultName}”: ${saved.path}`;
    } else {
      message = `Saved to local folder: ${await writeMarkdown(rawDirectoryHandle, filename, markdown)}`;
    }
    await flashBadge("ok", "#2e6b48", message);
  } catch (error) {
    // A 2-second badge is too easy to miss when the capture needs the user to act.
    if (/sign in/i.test(error.message)) await showNeedsPopup(error.message);
    else await flashBadge("!", "#a8443a", error.message);
  }
});

function createContextMenus() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_PAGE,
      title: "Save page to Obsidian Wiki",
      contexts: ["page"]
    });

    chrome.contextMenus.create({
      id: MENU_SELECTION,
      title: "Save selection to Obsidian Wiki",
      contexts: ["selection"]
    });
  });
}

function isBlockedUrl(url = "") {
  return url.startsWith("chrome://") || url.startsWith("chrome-extension://");
}

async function showNeedsPopup(title) {
  await chrome.action.setTitle({ title });
  await flashBadge("set", "#84b88f", title);

  if (chrome.action.openPopup) {
    await chrome.action.openPopup();
  }
}

async function flashBadge(text, color, title) {
  await chrome.action.setBadgeText({ text });
  await chrome.action.setBadgeBackgroundColor({ color });
  if (title) {
    await chrome.action.setTitle({ title });
  }

  setTimeout(() => {
    chrome.action.setBadgeText({ text: "" });
  }, 2400);
}

async function hasWritePermission(directoryHandle) {
  const options = { mode: "readwrite" };
  return directoryHandle.queryPermission
    && await directoryHandle.queryPermission(options) === "granted";
}

async function extractPageFromTab(tabId) {
  const [{ result }] = await chrome.scripting.executeScript({
    target: { tabId },
    func: extractPage
  });

  return result;
}

function buildSelectionPage(info, tab) {
  const selectedText = (info.selectionText || "").trim();

  return {
    title: tab.title || "Selected web text",
    url: tab.url || info.pageUrl || info.frameUrl || "",
    description: "",
    selection: selectedText,
    text: "",
    selectionOnly: true
  };
}
