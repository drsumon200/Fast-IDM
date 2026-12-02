(() => {
  if (window.__udmInjected) return;
  window.__udmInjected = true;

  const STREAM_HOSTS = [
    "youtube.com", "youtu.be", "facebook.com", "fb.watch",
    "instagram.com", "tiktok.com", "x.com", "twitter.com",
    "vimeo.com", "dailymotion.com", "reddit.com", "twitch.tv"
  ];

  const QUALITIES = [
    { label: "Best MP4 (Max)", badge: "MAX", value: "Best MP4", icon: "🎬" },
    { label: "1080p Full HD", badge: "FHD", value: "1080p", icon: "📺" },
    { label: "720p HD", badge: "HD", value: "720p", icon: "📺" },
    { label: "480p SD", badge: "SD", value: "480p", icon: "📱" },
    { label: "360p Data Saver", badge: "360", value: "360p", icon: "📱" },
    { label: "Audio Only (MP3)", badge: "MP3", value: "Audio (MP3)", icon: "🎵" }
  ];

  let activeVideo = null;
  let hideTimer = null;
  let statusTimer = null;
  let isPinned = false;
  let isPointerInHost = false;
  let isSending = false;
  const dismissedVideos = new WeakSet();

  const host = document.createElement("div");
  Object.assign(host.style, {
    position: "fixed",
    zIndex: "2147483647",
    display: "none",
    top: "0px",
    left: "0px",
    margin: "0px",
    padding: "0px"
  });
  const shadow = host.attachShadow({ mode: "open" });

  shadow.innerHTML = `
    <style>
      * {
        box-sizing: border-box;
      }
      .udm-wrap {
        font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
        position: relative;
        display: inline-block;
        user-select: none;
        color: #fef7ed;
      }
      .udm-bar {
        display: flex;
        align-items: center;
        background: linear-gradient(135deg, #2b1d16 0%, #4b3325 34%, #1d4ed8 78%, #2563eb 100%);
        border: 1px solid rgba(251, 146, 60, 0.65);
        border-radius: 10px;
        box-shadow: 0 10px 26px rgba(15, 10, 7, 0.6), 0 0 0 1px rgba(59, 130, 246, 0.35);
        overflow: hidden;
        transition: transform 0.14s ease, box-shadow 0.14s ease;
      }
      .udm-wrap.pinned .udm-bar,
      .udm-wrap.open .udm-bar {
        box-shadow: 0 12px 30px rgba(37, 99, 235, 0.42), 0 0 0 1px rgba(253, 186, 116, 0.78);
      }
      .udm-btn {
        display: flex;
        align-items: center;
        gap: 7px;
        padding: 7px 12px;
        background: transparent;
        color: #ffffff;
        border: none;
        font-size: 12.5px;
        font-weight: 600;
        cursor: pointer;
        white-space: nowrap;
        font-family: inherit;
        letter-spacing: 0.1px;
      }
      .udm-logo {
        width: 18px;
        height: 18px;
        flex-shrink: 0;
        display: block;
        filter: drop-shadow(0 1px 2px rgba(0, 0, 0, 0.4));
      }
      .udm-btn:hover {
        background: rgba(253, 186, 116, 0.14);
      }
      .udm-arrow {
        font-size: 10px;
        color: #fdba74;
        opacity: 0.95;
        transition: transform 0.15s ease;
      }
      .udm-wrap.open .udm-arrow,
      .udm-wrap.pinned .udm-arrow {
        transform: rotate(180deg);
      }
      .udm-close {
        display: flex;
        align-items: center;
        justify-content: center;
        width: 28px;
        height: 32px;
        background: rgba(35, 25, 20, 0.42);
        color: #fef7ed;
        border: none;
        border-left: 1px solid rgba(253, 186, 116, 0.25);
        font-size: 12px;
        cursor: pointer;
        font-family: inherit;
      }
      .udm-close:hover {
        background: rgba(239, 68, 68, 0.85);
        color: #ffffff;
      }
      /* Seamless bridge wrapper: padding-top eliminates any dead hover gap! */
      .udm-menu-bridge {
        display: none;
        position: absolute;
        top: 100%;
        right: 0;
        padding-top: 6px;
        min-width: 225px;
      }
      .udm-wrap.open .udm-menu-bridge,
      .udm-wrap.pinned .udm-menu-bridge {
        display: block;
      }
      .udm-wrap.open-up .udm-menu-bridge {
        top: auto;
        bottom: 100%;
        padding-top: 0;
        padding-bottom: 6px;
      }
      .udm-menu {
        background: rgba(35, 25, 20, 0.96);
        backdrop-filter: blur(12px);
        border: 1px solid rgba(251, 146, 60, 0.38);
        border-radius: 12px;
        padding: 6px;
        box-shadow: 0 16px 38px rgba(0, 0, 0, 0.68), 0 0 0 1px rgba(59, 130, 246, 0.18);
        max-height: 290px;
        overflow-y: auto;
        overscroll-behavior: contain;
      }
      .udm-menu::-webkit-scrollbar {
        width: 5px;
      }
      .udm-menu::-webkit-scrollbar-thumb {
        background: rgba(251, 146, 60, 0.38);
        border-radius: 999px;
      }
      .udm-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 5px 9px 7px;
        border-bottom: 1px solid rgba(253, 186, 116, 0.18);
        margin-bottom: 5px;
      }
      .udm-title {
        font-size: 10.5px;
        font-weight: 700;
        color: #fdba74;
        text-transform: uppercase;
        letter-spacing: 0.7px;
      }
      .udm-pin-hint {
        font-size: 10px;
        color: #cbd5e1;
      }
      .udm-wrap.pinned .udm-pin-hint {
        color: #38bdf8;
        font-weight: 600;
      }
      .udm-item {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        width: 100%;
        text-align: left;
        background: transparent;
        color: #fef7ed;
        border: none;
        border-radius: 8px;
        padding: 8px 10px;
        font-size: 12.5px;
        font-weight: 500;
        cursor: pointer;
        font-family: inherit;
        transition: background 0.12s ease, color 0.12s ease;
      }
      .udm-item:hover {
        background: linear-gradient(90deg, rgba(37, 99, 235, 0.88), rgba(251, 146, 60, 0.78));
        color: #ffffff;
      }
      .udm-item-left {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .udm-badge {
        font-size: 9.5px;
        font-weight: 700;
        padding: 2px 6px;
        border-radius: 5px;
        background: rgba(59, 130, 246, 0.2);
        color: #fdba74;
        border: 1px solid rgba(251, 146, 60, 0.36);
        letter-spacing: 0.4px;
      }
      .udm-item:hover .udm-badge {
        background: rgba(255, 255, 255, 0.22);
        color: #ffffff;
        border-color: rgba(255, 255, 255, 0.35);
      }
    </style>
    <div class="udm-wrap" id="wrap">
      <div class="udm-bar">
        <button class="udm-btn" id="mainBtn" type="button">
          <svg class="udm-logo" viewBox="0 0 256 256" width="18" height="18" aria-hidden="true">
            <defs>
              <linearGradient id="udmBrownBg" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#5c3a26" />
                <stop offset="50%" stop-color="#3a251a" />
                <stop offset="100%" stop-color="#211610" />
              </linearGradient>
              <linearGradient id="udmBlueArrow" x1="0%" y1="0%" x2="0%" y2="100%">
                <stop offset="0%" stop-color="#38bdf8" />
                <stop offset="55%" stop-color="#3b82f6" />
                <stop offset="100%" stop-color="#1d4ed8" />
              </linearGradient>
              <linearGradient id="udmOrangeAccent" x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stop-color="#fdba74" />
                <stop offset="50%" stop-color="#fb923c" />
                <stop offset="100%" stop-color="#f59e0b" />
              </linearGradient>
            </defs>
            <rect x="10" y="10" width="236" height="236" rx="54" fill="url(#udmBrownBg)" stroke="#fb923c" stroke-opacity="0.8" stroke-width="8" />
            <path d="M 78 40 L 128 66 L 178 40 L 178 58 L 128 84 L 78 58 Z" fill="url(#udmOrangeAccent)" />
            <rect x="106" y="90" width="44" height="44" rx="10" fill="url(#udmBlueArrow)" />
            <path d="M 70 120 L 186 120 Q 194 120 189 127 L 134 180 Q 128 186 122 180 L 67 127 Q 62 120 70 120 Z" fill="url(#udmBlueArrow)" />
            <rect x="56" y="192" width="144" height="22" rx="11" fill="url(#udmOrangeAccent)" />
          </svg>
          <span id="btnLabel">Download this video</span>
          <span class="udm-arrow">▾</span>
        </button>
        <button class="udm-close" id="closeBtn" type="button" title="Hide popup">✕</button>
      </div>
      <div class="udm-menu-bridge" id="menuBridge">
        <div class="udm-menu" id="menu">
          <div class="udm-header">
            <span class="udm-title">Select Quality</span>
            <span class="udm-pin-hint" id="pinHint">Click to pin</span>
          </div>
        </div>
      </div>
    </div>
  `;

  document.documentElement.appendChild(host);

  const wrap = shadow.getElementById("wrap");
  const mainBtn = shadow.getElementById("mainBtn");
  const btnLabel = shadow.getElementById("btnLabel");
  const closeBtn = shadow.getElementById("closeBtn");
  const menu = shadow.getElementById("menu");
  const pinHint = shadow.getElementById("pinHint");

  function setPinned(pinned) {
    isPinned = pinned;
    wrap.classList.toggle("pinned", pinned);
    if (pinned) {
      wrap.classList.add("open");
      pinHint.textContent = "📌 Pinned";
    } else {
      pinHint.textContent = "Click to pin";
    }
  }

  function hidePopupNow() {
    clearTimeout(hideTimer);
    setPinned(false);
    wrap.classList.remove("open");
    host.style.display = "none";
    activeVideo = null;
  }

  function scheduleHide(delay = 650) {
    if (isPinned || isPointerInHost || isSending) return;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      if (isPinned || isPointerInHost || isSending) return;
      wrap.classList.remove("open");
      host.style.display = "none";
      activeVideo = null;
    }, delay);
  }

  // Populate quality tray
  QUALITIES.forEach((q) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "udm-item";

    const left = document.createElement("span");
    left.className = "udm-item-left";
    left.textContent = `${q.icon} ${q.label}`;

    const badge = document.createElement("span");
    badge.className = "udm-badge";
    badge.textContent = q.badge;

    item.appendChild(left);
    item.appendChild(badge);

    item.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      setPinned(false);
      wrap.classList.remove("open");
      triggerDownload(q.value);
    });
    menu.appendChild(item);
  });

  // Prevent scroll events inside the tray from closing or jittering anything
  menu.addEventListener("wheel", (e) => e.stopPropagation(), { passive: true });
  host.addEventListener("wheel", (e) => {
    clearTimeout(hideTimer);
    e.stopPropagation();
  }, { passive: true });

  function isStreamSite() {
    const h = window.location.hostname.toLowerCase();
    return STREAM_HOSTS.some((d) => h === d || h.endsWith("." + d));
  }

  function findFacebookVideoUrl(videoEl) {
    const pageUrl = window.location.href;
    if (/\/(watch|reel|videos|share\/v|share\/r)/i.test(pageUrl)) {
      return pageUrl;
    }
    let node = videoEl;
    for (let depth = 0; depth < 18 && node; depth++) {
      const links = node.querySelectorAll
        ? node.querySelectorAll('a[href*="/videos/"], a[href*="/watch"], a[href*="/reel/"], a[href*="/share/v"], a[href*="/posts/"]')
        : [];
      for (const a of links) {
        if (a.href && a.href.startsWith("http")) return a.href;
      }
      node = node.parentElement;
    }
    return pageUrl;
  }

  function positionHostForVideo(video) {
    if (!video) return;
    const rect = video.getBoundingClientRect();
    const top = Math.max(10, Math.min(window.innerHeight - 60, rect.top + 12));
    const left = Math.max(10, Math.min(window.innerWidth - 235, rect.right - 225));
    host.style.top = top + "px";
    host.style.left = left + "px";
    wrap.classList.toggle("open-up", top > window.innerHeight - 310);
  }

  function showPopupForVideo(video) {
    clearTimeout(hideTimer);
    activeVideo = video;
    positionHostForVideo(video);
    host.style.display = "block";
  }

  // Track pointer entering/leaving the shadow host reliably
  host.addEventListener("pointerenter", () => {
    isPointerInHost = true;
    clearTimeout(hideTimer);
    wrap.classList.add("open");
  });

  host.addEventListener("pointerleave", () => {
    isPointerInHost = false;
    if (!isPinned) {
      wrap.classList.remove("open");
      scheduleHide(550);
    }
  });

  // Clicking "Download this video" pins/keeps the full tray visible & still!
  mainBtn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    clearTimeout(hideTimer);
    if (!isPinned) {
      setPinned(true);
    } else {
      setPinned(false);
      wrap.classList.remove("open");
    }
  });

  closeBtn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (activeVideo) dismissedVideos.add(activeVideo);
    hidePopupNow();
  });

  // Click outside unpins and closes the tray
  document.addEventListener(
    "pointerdown",
    (e) => {
      if (!isPinned) return;
      const path = e.composedPath ? e.composedPath() : [];
      if (path.includes(host) || e.target === host) return;
      setPinned(false);
      wrap.classList.remove("open");
      scheduleHide(250);
    },
    true
  );

  // Keep popup rock-still on scroll when pinned or pointer is inside popup
  window.addEventListener(
    "scroll",
    () => {
      if (host.style.display !== "block") return;
      if (isPinned || isPointerInHost) {
        clearTimeout(hideTimer);
        return;
      }
      if (activeVideo) {
        const r = activeVideo.getBoundingClientRect();
        if (r.bottom < 0 || r.top > window.innerHeight) {
          scheduleHide(150);
        } else {
          positionHostForVideo(activeVideo);
        }
      }
    },
    { passive: true, capture: true }
  );

  // Detect mouse hover over any visible <video>
  let lastCheck = 0;
  document.addEventListener("mousemove", (e) => {
    if (isPinned || isPointerInHost || isSending) return;
    const path = e.composedPath ? e.composedPath() : [];
    if (e.target === host || path.includes(host)) return;

    const now = Date.now();
    if (now - lastCheck < 80) return;
    lastCheck = now;

    const videos = document.querySelectorAll("video");
    for (const v of videos) {
      if (dismissedVideos.has(v)) continue;
      const r = v.getBoundingClientRect();
      if (
        r.width >= 150 &&
        r.height >= 100 &&
        e.clientX >= r.left &&
        e.clientX <= r.right &&
        e.clientY >= r.top &&
        e.clientY <= r.bottom
      ) {
        showPopupForVideo(v);
        return;
      }
    }
    if (host.style.display === "block" && !wrap.classList.contains("open")) {
      scheduleHide(650);
    }
  });

  function sendUrl(url, isStream, quality) {
    clearTimeout(statusTimer);
    isSending = true;
    btnLabel.textContent = `Sending (${quality})...`;
    chrome.runtime.sendMessage(
      { action: "send_to_udm", url, referer: window.location.href, is_stream: isStream, quality },
      (resp) => {
        const err = chrome.runtime.lastError;
        isSending = false;
        if (!err && resp && resp.ok) {
          btnLabel.textContent = `✓ Sent (${quality})`;
        } else {
          btnLabel.textContent = "⚠ Run/Install UniversalDM";
        }
        statusTimer = setTimeout(() => {
          btnLabel.textContent = "Download this video";
          if (!isPinned && !isPointerInHost) {
            scheduleHide(400);
          }
        }, 2500);
      }
    );
  }

  function triggerDownload(quality) {
    const hostName = window.location.hostname.toLowerCase();

    // 1. Facebook (Feed, Watch, Reels)
    if (hostName.includes("facebook.com") || hostName.includes("fb.watch")) {
      sendUrl(findFacebookVideoUrl(activeVideo), true, quality);
      return;
    }

    // 2. YouTube, TikTok, Instagram, X, Vimeo, etc.
    if (isStreamSite()) {
      sendUrl(window.location.href, true, quality);
      return;
    }

    // 3. Direct HTML5 video
    let videoUrl = "";
    if (activeVideo) {
      videoUrl = activeVideo.currentSrc || activeVideo.src || "";
      if (!videoUrl) {
        const srcEl = activeVideo.querySelector("source[src]");
        if (srcEl) videoUrl = srcEl.src;
      }
    }

    if (videoUrl.startsWith("http://") || videoUrl.startsWith("https://")) {
      sendUrl(videoUrl, false, quality);
      return;
    }

    // 4. Fallback
    chrome.runtime.sendMessage({ action: "get_detected_videos" }, (resp) => {
      const list = (resp && resp.videos) || [];
      if (list.length > 0) {
        sendUrl(list[list.length - 1], false, quality);
      } else {
        sendUrl(window.location.href, true, quality);
      }
    });
  }
})();
