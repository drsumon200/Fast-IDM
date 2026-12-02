const NATIVE_HOST_NAME = "com.drsumon200.fast_idm";
const APP_ENDPOINT = "http://127.0.0.1:9876/download";
const tabVideos = {};

function encodeBase64Url(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function getExtensionOrigin() {
  try {
    return chrome.runtime.getURL("");
  } catch {
    return "";
  }
}

async function sendViaHttp(payload) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 150);
  try {
    const res = await fetch(APP_ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    return res.ok;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

function sendViaNativeHost(payload) {
  return new Promise((resolve) => {
    if (!chrome.runtime || typeof chrome.runtime.sendNativeMessage !== "function") {
      resolve({ ok: false, error: "nativeMessaging unavailable" });
      return;
    }
    try {
      chrome.runtime.sendNativeMessage(
        NATIVE_HOST_NAME,
        { action: "download", ...payload },
        (response) => {
          const err = chrome.runtime.lastError;
          if (err) {
            resolve({ ok: false, error: err.message || "Native host error" });
            return;
          }
          resolve({ ok: Boolean(response && response.ok), error: (response && response.error) || "" });
        }
      );
    } catch (e) {
      resolve({ ok: false, error: String(e) });
    }
  });
}

function sendViaProtocolFallback(payload) {
  return new Promise((resolve) => {
    try {
      const b64 = encodeBase64Url(JSON.stringify(payload));
      const protocolUrl = `fastidm://download?b64=${b64}`;
      chrome.tabs.create({ url: protocolUrl, active: false }, (tab) => {
        if (chrome.runtime.lastError || !tab) {
          resolve(false);
          return;
        }
        setTimeout(() => {
          chrome.tabs.remove(tab.id, () => {
            void chrome.runtime.lastError;
          });
        }, 1800);
        resolve(true);
      });
    } catch {
      resolve(false);
    }
  });
}

async function sendToApp(url, referer = "", is_stream = false, quality = "") {
  const payload = {
    url,
    referer,
    is_stream,
    quality,
    origin: getExtensionOrigin()
  };

  if (await sendViaHttp(payload)) {
    return { ok: true, method: "http" };
  }

  const nativeRes = await sendViaNativeHost(payload);
  if (nativeRes.ok) {
    return { ok: true, method: "native" };
  }

  const protoOk = await sendViaProtocolFallback(payload);
  if (protoOk) {
    return { ok: true, method: "protocol" };
  }

  return { ok: false, error: nativeRes.error || "Could not launch Universal Download Manager" };
}

function createContextMenu() {
  chrome.contextMenus.removeAll(() => {
    void chrome.runtime.lastError;
    chrome.contextMenus.create(
      {
        id: "udm-download",
        title: "⬇ Download with Universal DM",
        contexts: ["link", "video", "audio", "page"]
      },
      () => {
        void chrome.runtime.lastError;
      }
    );
  });
}

// Add IDM-style Right-Click Menu
chrome.runtime.onInstalled.addListener(createContextMenu);
chrome.runtime.onStartup.addListener(createContextMenu);

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== "udm-download") return;
  const targetUrl = info.linkUrl || info.srcUrl || info.pageUrl || (tab && tab.url);
  if (targetUrl) {
    sendToApp(targetUrl, info.pageUrl || "", false);
  }
});

// Sniff direct video files loaded in tabs
chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    if (details.tabId < 0) return;
    const headers = details.responseHeaders || [];
    const ctHeader = headers.find((h) => h.name.toLowerCase() === "content-type");
    const contentType = ctHeader ? ctHeader.value.toLowerCase() : "";

    const isVideoMime = contentType.startsWith("video/");
    const isVideoExt = /\.(mp4|webm|mkv|mov|m4v)(\?|$)/i.test(details.url);

    if (isVideoMime || isVideoExt) {
      if (!tabVideos[details.tabId]) tabVideos[details.tabId] = [];
      const list = tabVideos[details.tabId];
      if (!list.includes(details.url)) {
        list.push(details.url);
        if (list.length > 10) list.shift();
      }
    }
  },
  { urls: ["<all_urls>"] },
  ["responseHeaders"]
);

chrome.tabs.onRemoved.addListener((tabId) => delete tabVideos[tabId]);
chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.status === "loading") delete tabVideos[tabId];
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.action === "get_detected_videos") {
    const tabId = sender.tab ? sender.tab.id : -1;
    sendResponse({ videos: tabVideos[tabId] || [] });
    return;
  }

  if (msg.action === "send_to_udm") {
    sendToApp(msg.url, msg.referer, msg.is_stream, msg.quality || "").then((result) =>
      sendResponse(result)
    );
    return true;
  }
});
