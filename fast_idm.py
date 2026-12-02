import os
import re
import sys
import json
import time
import zlib
import base64
import struct
import hashlib
import shutil
import platform
import threading
import subprocess
import urllib.request
import urllib.error
from urllib.parse import urlparse, unquote, parse_qs
from concurrent.futures import ThreadPoolExecutor
from http.server import HTTPServer, BaseHTTPRequestHandler

NATIVE_HOST_NAME = "com.drsumon200.fast_idm"
FIREFOX_EXTENSION_ID = "fast-idm@drsumon200"
BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 9876
BRIDGE_BASE_URL = f"http://{BRIDGE_HOST}:{BRIDGE_PORT}"


def get_app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_install_dir():
    if platform.system() == "Windows":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "FastDownloadManager")
    return os.path.join(os.path.expanduser("~"), ".local", "share", "FastDownloadManager")


def _resolve_assets_dir():
    app_dir = get_app_dir()
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "assets"))
    candidates.extend([
        os.path.join(app_dir, "assets"),
        os.path.join(app_dir, "_internal", "assets"),
        os.path.join(os.path.dirname(app_dir), "assets"),
        os.path.join(os.path.dirname(os.path.dirname(app_dir)), "assets"),
        os.path.join(get_install_dir(), "assets"),
    ])
    for cand in candidates:
        if cand and os.path.isdir(cand):
            return cand
    return None


def _resolve_asset_path(filename):
    app_dir = get_app_dir()
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "assets", filename))
    candidates.extend([
        os.path.join(app_dir, "assets", filename),
        os.path.join(app_dir, "_internal", "assets", filename),
        os.path.join(os.path.dirname(app_dir), "assets", filename),
        os.path.join(os.path.dirname(os.path.dirname(app_dir)), "assets", filename),
        os.path.join(get_install_dir(), "assets", filename),
    ])
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    return None


def _clean_subprocess_env():
    drop_keys = {
        "TCL_LIBRARY",
        "TK_LIBRARY",
        "_MEIPASS2",
        "_PYI_APPLICATION_HOME_DIR",
        "_PYI_ARCHIVE_FILE",
        "_PYI_SPLASH_IPC",
    }
    return {k: v for k, v in os.environ.items() if k not in drop_keys}


def _encode_b64_payload(payload):
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_b64_payload(b64_str):
    padded = b64_str + "=" * (-len(b64_str) % 4)
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    return json.loads(raw.decode("utf-8"))


def _parse_protocol_url(uri):
    parsed = urlparse(uri)
    qs = parse_qs(parsed.query)
    if "b64" in qs and qs["b64"]:
        return _decode_b64_payload(qs["b64"][0])
    url = (qs.get("url") or [""])[0].strip()
    if not url:
        return None
    return {
        "url": url,
        "referer": (qs.get("referer") or [""])[0].strip(),
        "is_stream": (qs.get("is_stream") or ["0"])[0].lower() in ("1", "true", "yes"),
        "quality": (qs.get("quality") or [""])[0].strip(),
    }


def _is_port_open(timeout=0.06):
    import socket
    try:
        with socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _post_to_running_app(path, payload=None, timeout=0.6):
    if not _is_port_open(timeout=0.06):
        return False
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        f"{BRIDGE_BASE_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _is_running_app_alive(timeout=0.06):
    if not _is_port_open(timeout=timeout):
        return False
    req = urllib.request.Request(f"{BRIDGE_BASE_URL}/health", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=0.4) as resp:
            return resp.status == 200
    except Exception:
        return False


def _wait_for_app_ready(timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _is_running_app_alive(timeout=0.05):
            return True
        time.sleep(0.05)
    return False


def _launch_app_process(extra_args=None):
    if getattr(sys, "frozen", False):
        cmd = [sys.executable] + (extra_args or [])
    else:
        cmd = [sys.executable, os.path.abspath(__file__)] + (extra_args or [])

    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": _clean_subprocess_env(),
    }
    if platform.system() == "Windows":
        flags = 0
        for name in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
            flags |= getattr(subprocess, name, 0)
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True

    subprocess.Popen(cmd, **kwargs)


def _known_origins_path():
    return os.path.join(get_install_dir(), "known_origins.json")


def _load_known_origins():
    path = _known_origins_path()
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return [str(x) for x in data if isinstance(x, str) and x.startswith("chrome-extension://")]
    except Exception:
        pass
    return []


def _save_known_origin(origin):
    if not isinstance(origin, str) or not origin.startswith("chrome-extension://"):
        return False
    if not origin.endswith("/"):
        origin += "/"
    origins = set(_load_known_origins())
    if origin in origins:
        return False
    origins.add(origin)
    os.makedirs(get_install_dir(), exist_ok=True)
    with open(_known_origins_path(), "w", encoding="utf-8") as f:
        json.dump(sorted(origins), f, indent=2)
    return True


def _compute_chrome_unpacked_id(folder_path):
    abs_path = os.path.abspath(folder_path).rstrip("\\/")
    if len(abs_path) >= 2 and abs_path[1] == ":":
        abs_path = abs_path[0].upper() + abs_path[1:]
    digest = hashlib.sha256(abs_path.encode("utf-16le")).hexdigest()
    return "".join(chr(ord("a") + int(ch, 16)) for ch in digest[:32])


def _discover_chromium_extension_origins():
    origins = set(_load_known_origins())

    # Deterministic unpacked IDs for likely Extension locations
    candidate_ext_dirs = [
        os.path.join(get_app_dir(), "Extension"),
        os.path.join(os.path.dirname(get_app_dir()), "Extension"),
        os.path.join(os.path.dirname(os.path.dirname(get_app_dir())), "Extension"),
        os.path.join(get_install_dir(), "Extension"),
    ]
    for ext_dir in candidate_ext_dirs:
        if os.path.isdir(ext_dir):
            ext_id = _compute_chrome_unpacked_id(ext_dir)
            origins.add(f"chrome-extension://{ext_id}/")

    # Scan installed Chromium-based browser profiles for already-loaded extensions
    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        user_data_dirs = [
            os.path.join(local_app, "Google", "Chrome", "User Data"),
            os.path.join(local_app, "Microsoft", "Edge", "User Data"),
            os.path.join(local_app, "BraveSoftware", "Brave-Browser", "User Data"),
            os.path.join(local_app, "Vivaldi", "User Data"),
            os.path.join(local_app, "Chromium", "User Data"),
            os.path.join(os.environ.get("APPDATA", ""), "Opera Software", "Opera Stable"),
        ]
        for ud in user_data_dirs:
            if not os.path.isdir(ud):
                continue
            try:
                entries = [ud] + [
                    os.path.join(ud, name)
                    for name in os.listdir(ud)
                    if os.path.isdir(os.path.join(ud, name))
                ]
            except OSError:
                continue
            for profile_dir in entries:
                for pref_name in ("Preferences", "Secure Preferences"):
                    pref_path = os.path.join(profile_dir, pref_name)
                    if not os.path.isfile(pref_path):
                        continue
                    try:
                        with open(pref_path, "r", encoding="utf-8", errors="ignore") as f:
                            pdata = json.load(f)
                        exts = pdata.get("extensions", {}).get("settings", {})
                        for eid, info in exts.items():
                            if not isinstance(info, dict):
                                continue
                            manifest = info.get("manifest") or {}
                            name = str(manifest.get("name", ""))
                            epath = str(info.get("path", ""))
                            if (
                                "Universal Download Manager" in name
                                or "Fast IDM" in name
                                or epath.lower().endswith("\\fast idm\\extension")
                                or epath.lower().endswith("\\fast idm 26\\extension")
                                or epath.lower().endswith("\\fastdownloadmanager\\extension")
                            ):
                                origins.add(f"chrome-extension://{eid}/")
                    except Exception:
                        pass

    return sorted(origins)


def _resolve_app_exe_target(target_exe=None):
    if target_exe and os.path.isfile(target_exe):
        return os.path.abspath(target_exe)
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    installed_exe = os.path.join(get_install_dir(), "FastDownloadManager.exe")
    if os.path.isfile(installed_exe):
        return installed_exe
    return None


def _resolve_native_host_target(target_exe=None):
    install_dir = get_install_dir()
    app_dir = get_app_dir()
    for cand in (
        os.path.join(install_dir, "FastIdmHost.exe"),
        os.path.join(app_dir, "FastIdmHost.exe"),
    ):
        if os.path.isfile(cand):
            return os.path.abspath(cand)

    app_target = _resolve_app_exe_target(target_exe)
    if app_target:
        return app_target

    # Source mode fallback wrapper
    os.makedirs(install_dir, exist_ok=True)
    cmd_path = os.path.join(install_dir, "fast_idm_native_host.cmd")
    script_path = os.path.abspath(__file__)
    with open(cmd_path, "w", encoding="utf-8") as f:
        f.write(f'@echo off\r\n"{sys.executable}" "{script_path}" --native-host %*\r\n')
    return cmd_path


def register_browser_bridge(target_exe=None):
    if platform.system() != "Windows":
        return []
    import winreg

    install_dir = get_install_dir()
    os.makedirs(install_dir, exist_ok=True)
    host_exe = _resolve_native_host_target(target_exe)
    app_target = _resolve_app_exe_target(target_exe) or host_exe
    origins = _discover_chromium_extension_origins()

    chromium_manifest_path = os.path.join(install_dir, f"{NATIVE_HOST_NAME}.chromium.json")
    firefox_manifest_path = os.path.join(install_dir, f"{NATIVE_HOST_NAME}.firefox.json")

    chromium_manifest = {
        "name": NATIVE_HOST_NAME,
        "description": "Universal Download Manager Native Messaging Host",
        "path": host_exe,
        "type": "stdio",
        "allowed_origins": origins if origins else ["chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/"],
    }
    firefox_manifest = {
        "name": NATIVE_HOST_NAME,
        "description": "Universal Download Manager Native Messaging Host",
        "path": host_exe,
        "type": "stdio",
        "allowed_extensions": [FIREFOX_EXTENSION_ID],
    }

    with open(chromium_manifest_path, "w", encoding="utf-8") as f:
        json.dump(chromium_manifest, f, indent=2)
    with open(firefox_manifest_path, "w", encoding="utf-8") as f:
        json.dump(firefox_manifest, f, indent=2)

    chromium_reg_roots = [
        rf"Software\Google\Chrome\NativeMessagingHosts\{NATIVE_HOST_NAME}",
        rf"Software\Microsoft\Edge\NativeMessagingHosts\{NATIVE_HOST_NAME}",
        rf"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\{NATIVE_HOST_NAME}",
        rf"Software\Vivaldi\NativeMessagingHosts\{NATIVE_HOST_NAME}",
        rf"Software\Chromium\NativeMessagingHosts\{NATIVE_HOST_NAME}",
        rf"Software\Opera Software\Opera Stable\NativeMessagingHosts\{NATIVE_HOST_NAME}",
    ]
    for subkey in chromium_reg_roots:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, chromium_manifest_path)

    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER, rf"Software\Mozilla\NativeMessagingHosts\{NATIVE_HOST_NAME}"
    ) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, firefox_manifest_path)

    # Custom protocol fallback (fastidm://...)
    proto_cmd = (
        f'"{app_target}" "%1"'
        if app_target.lower().endswith(".exe")
        else f'"{sys.executable}" "{os.path.abspath(__file__)}" "%1"'
    )
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\fastidm") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:Universal Download Manager Protocol")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\fastidm\shell\open\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, proto_cmd)

    return origins


def _create_windows_shortcut(lnk_path, target_path, working_dir, icon_path=None):
    if platform.system() != "Windows":
        return
    icon_loc = f"{icon_path},0" if (icon_path and os.path.isfile(icon_path)) else f"{target_path},0"
    ps_script = (
        '$ws = New-Object -ComObject WScript.Shell; '
        f'$s = $ws.CreateShortcut("{lnk_path}"); '
        f'$s.TargetPath = "{target_path}"; '
        f'$s.WorkingDirectory = "{working_dir}"; '
        f'$s.IconLocation = "{icon_loc}"; '
        '$s.Description = "Universal Download Manager"; '
        '$s.Save()'
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
        capture_output=True,
        creationflags=flags,
        timeout=15,
    )


def install_to_pc():
    install_dir = get_install_dir()
    os.makedirs(install_dir, exist_ok=True)
    app_dir = get_app_dir()

    # Locate source exe (prefer --onedir build if present)
    if getattr(sys, "frozen", False):
        src_exe = os.path.abspath(sys.executable)
    else:
        onedir_exe = os.path.join(app_dir, "dist", "FastDownloadManager", "FastDownloadManager.exe")
        onefile_exe = os.path.join(app_dir, "dist", "FastDownloadManager.exe")
        src_exe = onedir_exe if os.path.isfile(onedir_exe) else (onefile_exe if os.path.isfile(onefile_exe) else None)

    installed_exe = os.path.join(install_dir, "FastDownloadManager.exe")
    if src_exe and os.path.isfile(src_exe):
        src_dir = os.path.dirname(src_exe)
        src_internal = os.path.join(src_dir, "_internal")
        dest_internal = os.path.join(install_dir, "_internal")
        if os.path.isdir(src_internal) and os.path.normcase(src_dir) != os.path.normcase(install_dir):
            shutil.copytree(src_internal, dest_internal, dirs_exist_ok=True)
        if os.path.normcase(src_exe) != os.path.normcase(installed_exe):
            shutil.copy2(src_exe, installed_exe)

    # Copy FastIdmHost.exe if available
    for host_cand in (
        os.path.join(app_dir, "FastIdmHost.exe"),
        os.path.join(app_dir, "_internal", "FastIdmHost.exe"),
        os.path.join(os.path.dirname(app_dir), "FastIdmHost.exe"),
        os.path.join(os.path.dirname(os.path.dirname(app_dir)), "FastIdmHost.exe"),
    ):
        if os.path.isfile(host_cand):
            dest_host = os.path.join(install_dir, "FastIdmHost.exe")
            if os.path.normcase(os.path.abspath(host_cand)) != os.path.normcase(os.path.abspath(dest_host)):
                shutil.copy2(host_cand, dest_host)
            break

    # Copy Extension folder alongside installed exe for convenience
    for ext_candidate in (
        os.path.join(app_dir, "Extension"),
        os.path.join(os.path.dirname(app_dir), "Extension"),
        os.path.join(os.path.dirname(os.path.dirname(app_dir)), "Extension"),
    ):
        if os.path.isdir(ext_candidate):
            dest_ext = os.path.join(install_dir, "Extension")
            if os.path.normcase(os.path.abspath(ext_candidate)) != os.path.normcase(os.path.abspath(dest_ext)):
                shutil.copytree(ext_candidate, dest_ext, dirs_exist_ok=True)
            break

    # Copy assets folder (logo.svg, logo.ico) for window & shortcut icons
    assets_src = _resolve_assets_dir()
    dest_assets = os.path.join(install_dir, "assets")
    if assets_src and os.path.isdir(assets_src):
        if os.path.normcase(os.path.abspath(assets_src)) != os.path.normcase(os.path.abspath(dest_assets)):
            shutil.copytree(assets_src, dest_assets, dirs_exist_ok=True)

    target_exe = installed_exe if os.path.isfile(installed_exe) else None
    origins = register_browser_bridge(target_exe)

    if platform.system() == "Windows" and target_exe:
        desktop_lnk = os.path.join(os.path.expanduser("~"), "Desktop", "Universal Download Manager.lnk")
        start_menu_dir = os.path.join(
            os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs"
        )
        start_lnk = os.path.join(start_menu_dir, "Universal Download Manager.lnk")
        installed_ico = os.path.join(dest_assets, "logo.ico")
        shortcut_ico = installed_ico if os.path.isfile(installed_ico) else _resolve_asset_path("logo.ico")
        for lnk in (desktop_lnk, start_lnk):
            try:
                os.makedirs(os.path.dirname(lnk), exist_ok=True)
                _create_windows_shortcut(lnk, target_exe, install_dir, icon_path=shortcut_ico)
            except Exception:
                pass

    return target_exe or _resolve_native_host_target(None), install_dir, origins


def _is_native_host_invocation(argv):
    for arg in argv[1:]:
        if arg == "--native-host":
            return True
        if arg.startswith(("chrome-extension://", "moz-extension://")):
            return True
        if arg.lower().endswith(".json") and NATIVE_HOST_NAME in os.path.basename(arg).lower():
            return True
    return False


def _get_binary_stdio():
    stdin_buf = getattr(sys.stdin, "buffer", None)
    stdout_buf = getattr(sys.stdout, "buffer", None)
    if os.name == "nt":
        import msvcrt
        import ctypes

        if stdin_buf is not None:
            try:
                msvcrt.setmode(stdin_buf.fileno(), os.O_BINARY)
            except Exception:
                pass
        else:
            h_in = ctypes.windll.kernel32.GetStdHandle(-10)
            if h_in not in (0, -1):
                fd_in = msvcrt.open_osfhandle(h_in, os.O_RDONLY | os.O_BINARY)
                stdin_buf = os.fdopen(fd_in, "rb", buffering=0)

        if stdout_buf is not None:
            try:
                msvcrt.setmode(stdout_buf.fileno(), os.O_BINARY)
            except Exception:
                pass
        else:
            h_out = ctypes.windll.kernel32.GetStdHandle(-11)
            if h_out not in (0, -1):
                fd_out = msvcrt.open_osfhandle(h_out, os.O_WRONLY | os.O_BINARY)
                stdout_buf = os.fdopen(fd_out, "wb", buffering=0)

    return stdin_buf, stdout_buf


def _read_native_message(stdin_buf):
    raw_len = stdin_buf.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len <= 0 or msg_len > 10 * 1024 * 1024:
        return None
    chunks = []
    remaining = msg_len
    while remaining > 0:
        part = stdin_buf.read(remaining)
        if not part:
            break
        chunks.append(part)
        remaining -= len(part)
    data = b"".join(chunks)
    if len(data) < msg_len:
        return None
    return json.loads(data.decode("utf-8"))


def _write_native_message(stdout_buf, obj):
    encoded = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    stdout_buf.write(struct.pack("<I", len(encoded)))
    stdout_buf.write(encoded)
    stdout_buf.flush()


def _run_native_host():
    stdin_buf, stdout_buf = _get_binary_stdio()
    if stdin_buf is None or stdout_buf is None:
        return 1

    try:
        msg = _read_native_message(stdin_buf)
        if not msg:
            _write_native_message(stdout_buf, {"ok": False, "error": "Empty message"})
            return 0

        origin = str(msg.get("origin", "")).strip()
        if origin and _save_known_origin(origin):
            try:
                register_browser_bridge()
            except Exception:
                pass

        url = str(msg.get("url", "")).strip()
        if not url.startswith(("http://", "https://")):
            _write_native_message(stdout_buf, {"ok": False, "error": "Invalid URL"})
            return 0

        payload = {
            "url": url,
            "referer": str(msg.get("referer", "")).strip(),
            "is_stream": bool(msg.get("is_stream", False)),
            "quality": str(msg.get("quality", "")).strip(),
            "origin": origin,
        }

        # 1. Try already running app first
        if _post_to_running_app("/download", payload, timeout=0.8):
            _write_native_message(stdout_buf, {"ok": True, "launched": False})
            return 0

        # 2. App is stopped -> launch it with the download payload and wait until bridge is ready
        b64 = _encode_b64_payload(payload)
        _launch_app_process(["--enqueue-b64", b64])
        if _wait_for_app_ready(timeout=15.0):
            _write_native_message(stdout_buf, {"ok": True, "launched": True})
        else:
            _write_native_message(stdout_buf, {"ok": False, "error": "App launch timed out"})
        return 0
    except Exception as exc:
        try:
            _write_native_message(stdout_buf, {"ok": False, "error": str(exc)})
        except Exception:
            pass
        return 1


if _is_native_host_invocation(sys.argv):
    sys.exit(_run_native_host())

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

_import_lock = threading.Lock()
_requests_mod = None
_yt_dlp_mod = None


def _get_requests():
    global _requests_mod
    if _requests_mod is None:
        with _import_lock:
            if _requests_mod is None:
                import requests as _req
                _requests_mod = _req
    return _requests_mod


def _get_yt_dlp():
    global _yt_dlp_mod
    if _yt_dlp_mod is None:
        with _import_lock:
            if _yt_dlp_mod is None:
                import yt_dlp as _yt
                _yt_dlp_mod = _yt
    return _yt_dlp_mod


def _prewarm_heavy_imports():
    def _warm():
        try:
            _get_requests()
            _get_yt_dlp()
        except Exception:
            pass

    threading.Thread(target=_warm, daemon=True).start()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    )
}

STREAMING_DOMAINS = (
    "youtube.com", "youtu.be", "facebook.com", "fb.watch", "fb.com",
    "instagram.com", "tiktok.com", "twitter.com", "x.com", "vimeo.com",
    "dailymotion.com", "reddit.com", "twitch.tv", "soundcloud.com",
    "bilibili.com", "rumble.com"
)


class _PauseSignal(Exception):
    pass


class _StopSignal(Exception):
    pass


class _CancelSignal(Exception):
    pass


class _SilentLogger:
    def debug(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        pass


def find_ffmpeg_dir():
    app_dir = get_app_dir()
    exe_name = "ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg"
    local_ffmpeg = os.path.join(app_dir, exe_name)
    if os.path.isfile(local_ffmpeg):
        return app_dir
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return os.path.dirname(sys_ffmpeg)
    return None


def is_streaming_url(url):
    try:
        host = urlparse(url).netloc.lower()
        return any(host == d or host.endswith("." + d) for d in STREAMING_DOMAINS)
    except Exception:
        return False


def format_bytes(size):
    if size is None or size < 0:
        return "Unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.2f} PB"


def format_eta(seconds):
    if seconds is None or seconds < 0 or seconds > 86400 * 7:
        return "--:--"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def extract_filename(url, headers):
    cd = headers.get("Content-Disposition", "")
    name = ""
    if cd:
        match = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.IGNORECASE)
        if match:
            name = unquote(match.group(1)).strip('"\'')
        else:
            match = re.search(r'filename="?([^";]+)"?', cd, re.IGNORECASE)
            if match:
                name = unquote(match.group(1)).strip('"\'')

    if not name:
        path = unquote(urlparse(url).path)
        name = os.path.basename(path)

    name = re.sub(r'[<>:"/\\|?*]', "_", name).strip()
    return name if name else "downloaded_file"


def get_unique_filepath(folder, filename):
    base, ext = os.path.splitext(filename)
    filepath = os.path.join(folder, filename)
    counter = 1
    while os.path.exists(filepath):
        filepath = os.path.join(folder, f"{base} ({counter}){ext}")
        counter += 1
    return filepath


class DownloadTask:
    def __init__(self, task_id, url, save_dir, num_threads=8, quality="Best MP4", referer="", force_ytdlp=False):
        self.task_id = task_id
        self.url = url.strip()
        self.save_dir = save_dir
        self.num_threads = max(1, int(num_threads))
        self.quality = quality
        self.referer = referer
        self.engine = "ytdlp" if (force_ytdlp or is_streaming_url(self.url)) else "auto"

        self.filename = "Connecting..."
        self.filepath = ""
        self.total_size = -1
        self.supports_range = False
        self.status = "Starting..."
        self.error_msg = ""

        # HTTP engine state
        self.chunks = []
        self.chunk_progress = []

        # yt-dlp engine state
        self.yt_downloaded = 0

        self.speed = 0.0
        self.eta = None
        self._last_bytes = 0
        self._last_time = time.time()

        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()
        self._generation = 0
        self.worker_thread = None

    def _get_headers(self):
        h = dict(HEADERS)
        if self.referer:
            h["Referer"] = self.referer
        return h

    def get_downloaded(self):
        if self.engine == "ytdlp":
            return self.yt_downloaded
        return sum(self.chunk_progress)

    def get_progress_percent(self):
        if self.status == "Completed":
            return 100.0
        if self.total_size > 0:
            return min(100.0, (self.get_downloaded() / self.total_size) * 100.0)
        return 0.0

    def update_speed_and_eta(self):
        if self.engine == "ytdlp":
            if self.status != "Downloading":
                self.speed = 0.0
                self.eta = None
            return

        now = time.time()
        dt = now - self._last_time
        if dt >= 0.4:
            current = self.get_downloaded()
            if self.status == "Downloading":
                instant = max(0.0, (current - self._last_bytes) / dt)
                self.speed = instant if self.speed == 0 else (0.6 * instant + 0.4 * self.speed)
                if self.speed > 0 and self.total_size > 0:
                    self.eta = max(0, self.total_size - current) / self.speed
                else:
                    self.eta = None
            else:
                self.speed = 0.0
                self.eta = None
            self._last_bytes = current
            self._last_time = now

    def start(self):
        if self.worker_thread and self.worker_thread.is_alive():
            if not (self.stop_event.is_set() or self.pause_event.is_set() or self.cancel_event.is_set()):
                return
            self.worker_thread.join(timeout=0.35)
        self.pause_event.clear()
        self.stop_event.clear()
        self.cancel_event.clear()
        self.error_msg = ""
        self._generation += 1
        gen = self._generation
        self._last_time = time.time()
        self._last_bytes = self.get_downloaded()
        self.worker_thread = threading.Thread(target=self._run, args=(gen,), daemon=True)
        self.worker_thread.start()

    def pause(self):
        if self.status not in ("Completed", "Cancelled", "Stopped", "Error", "Paused", "Pausing..."):
            self.pause_event.set()
            self.status = "Pausing..."

    def stop(self):
        if self.status not in ("Completed", "Cancelled", "Stopped"):
            self.stop_event.set()
            self.pause_event.set()
            self.speed = 0.0
            self.eta = None
            self.status = "Stopped"

    def resume(self):
        if self.status in ("Paused", "Stopped", "Error"):
            self.status = "Resuming..."
            self.start()

    def cancel(self):
        self.cancel_event.set()
        self.stop_event.set()
        self.pause_event.set()
        self.speed = 0.0
        self.eta = None
        self.status = "Cancelled"
        threading.Thread(target=self._cleanup_after_cancel, daemon=True).start()

    def _cleanup_after_cancel(self):
        if self.worker_thread and self.worker_thread.is_alive():
            self.worker_thread.join(timeout=6)
        self._delete_temp_files()

    def _delete_temp_files(self):
        for _, _, part_path in self.chunks:
            try:
                if os.path.exists(part_path):
                    os.remove(part_path)
            except OSError:
                pass
        if self.engine == "ytdlp" and self.filepath:
            for candidate in (self.filepath + ".part", self.filepath + ".ytdl"):
                try:
                    if os.path.exists(candidate):
                        os.remove(candidate)
                except OSError:
                    pass

    # ---------------- YT-DLP ENGINE (YouTube, Facebook, 1000+ sites) ----------------
    def _build_ytdlp_format(self, ffmpeg_dir):
        q = self.quality
        if q == "Audio (MP3)":
            return "bestaudio/best" if ffmpeg_dir else "bestaudio[ext=m4a]/bestaudio/best"

        height_map = {"1080p": 1080, "720p": 720, "480p": 480, "360p": 360}
        if q in height_map:
            h = height_map[q]
            if ffmpeg_dir:
                return (
                    f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
                    f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best"
                )
            return f"best[height<={h}][ext=mp4]/best[height<={h}]/best"

        # Best MP4
        if ffmpeg_dir:
            return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        return "best[ext=mp4]/best"

    def _ytdlp_match_filter(self, info_dict, *, incomplete=False):
        if self.cancel_event.is_set():
            raise _CancelSignal()
        if self.stop_event.is_set():
            raise _StopSignal()
        if self.pause_event.is_set():
            raise _PauseSignal()
        return None

    def _ytdlp_progress_hook(self, d):
        if self.cancel_event.is_set():
            raise _CancelSignal()
        if self.stop_event.is_set():
            raise _StopSignal()
        if self.pause_event.is_set():
            raise _PauseSignal()

        fp = d.get("filename")
        if fp:
            self.filepath = fp
            self.filename = os.path.basename(fp)

        st = d.get("status")
        if st == "downloading":
            self.status = "Downloading"
            self.yt_downloaded = d.get("downloaded_bytes") or self.yt_downloaded
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                self.total_size = int(total)
            self.speed = d.get("speed") or 0.0
            self.eta = d.get("eta")
        elif st == "finished":
            self.status = "Merging / Processing..."
            self.speed = 0.0
            self.eta = 0

    def _ytdlp_pp_hook(self, d):
        if self.cancel_event.is_set():
            raise _CancelSignal()
        if self.stop_event.is_set():
            raise _StopSignal()
        if d.get("status") == "finished":
            fp = d.get("info_dict", {}).get("filepath")
            if fp:
                self.filepath = fp
                self.filename = os.path.basename(fp)

    def _run_ytdlp(self, gen=None):
        if gen is None:
            gen = self._generation
        self.engine = "ytdlp"
        self.status = f"Fetching ({self.quality})..."
        ffmpeg_dir = find_ffmpeg_dir()

        ydl_opts = {
            "outtmpl": os.path.join(self.save_dir, "%(title).110s [%(id)s].%(ext)s"),
            "windowsfilenames": True,
            "format": self._build_ytdlp_format(ffmpeg_dir),
            "continuedl": True,
            "noplaylist": True,
            "concurrent_fragment_downloads": min(self.num_threads, 8),
            "retries": 5,
            "fragment_retries": 5,
            "socket_timeout": 15,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "logger": _SilentLogger(),
            "match_filter": self._ytdlp_match_filter,
            "progress_hooks": [self._ytdlp_progress_hook],
            "postprocessor_hooks": [self._ytdlp_pp_hook],
        }

        if ffmpeg_dir:
            ydl_opts["ffmpeg_location"] = ffmpeg_dir
            if self.quality == "Audio (MP3)":
                ydl_opts["postprocessors"] = [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }]
            else:
                ydl_opts["merge_output_format"] = "mp4"

        try:
            yt_dlp = _get_yt_dlp()
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(self.url, download=True)
                if gen != self._generation:
                    return
                if info:
                    req = info.get("requested_downloads")
                    if req and isinstance(req, list) and req[0].get("filepath"):
                        self.filepath = req[0]["filepath"]
                    else:
                        self.filepath = ydl.prepare_filename(info)
                    self.filename = os.path.basename(self.filepath)

            if self.cancel_event.is_set():
                self.status = "Cancelled"
                self._delete_temp_files()
                return
            if self.stop_event.is_set():
                self.status = "Stopped"
                self.speed = 0.0
                self.eta = None
                return
            if self.pause_event.is_set():
                self.status = "Paused"
                return

            if self.filepath and os.path.exists(self.filepath):
                final_size = os.path.getsize(self.filepath)
                self.total_size = final_size
                self.yt_downloaded = final_size

            self.status = "Completed"
        except _CancelSignal:
            if gen == self._generation:
                self.status = "Cancelled"
                self._delete_temp_files()
        except _StopSignal:
            if gen == self._generation:
                self.status = "Stopped"
                self.speed = 0.0
                self.eta = None
        except _PauseSignal:
            if gen == self._generation:
                self.status = "Paused"
        except Exception as e:
            if gen != self._generation:
                return
            if self.cancel_event.is_set():
                self.status = "Cancelled"
            elif self.stop_event.is_set():
                self.status = "Stopped"
                self.speed = 0.0
                self.eta = None
            elif self.pause_event.is_set():
                self.status = "Paused"
            else:
                self.status = "Error"
                self.error_msg = str(e)

    # ---------------- MULTI-THREADED HTTP ENGINE (Direct Files) ----------------
    def _probe_http(self):
        self.status = "Probing..."
        requests = _get_requests()
        probe_headers = self._get_headers()
        probe_headers["Range"] = "bytes=0-0"

        with requests.get(self.url, headers=probe_headers, stream=True, timeout=20, allow_redirects=True) as resp:
            ctype = resp.headers.get("Content-Type", "").lower()
            cd = resp.headers.get("Content-Disposition", "").lower()

            if "text/html" in ctype and "attachment" not in cd:
                return False

            if resp.status_code == 416:
                with requests.get(self.url, headers=self._get_headers(), stream=True, timeout=20, allow_redirects=True) as r2:
                    r2.raise_for_status()
                    if "text/html" in r2.headers.get("Content-Type", "").lower() and "attachment" not in r2.headers.get("Content-Disposition", "").lower():
                        return False
                    self.filename = extract_filename(r2.url, r2.headers)
                    cl = r2.headers.get("Content-Length")
                    self.total_size = int(cl) if cl and cl.isdigit() else -1
                    self.supports_range = False
            else:
                resp.raise_for_status()
                self.filename = extract_filename(resp.url, resp.headers)

                if resp.status_code == 206:
                    self.supports_range = True
                    content_range = resp.headers.get("Content-Range", "")
                    match = re.search(r"/(\d+)$", content_range)
                    if match:
                        self.total_size = int(match.group(1))
                    else:
                        self.supports_range = False
                else:
                    self.supports_range = False
                    cl = resp.headers.get("Content-Length")
                    self.total_size = int(cl) if cl and cl.isdigit() else -1

        self.engine = "http"
        self.filepath = get_unique_filepath(self.save_dir, self.filename)
        self.filename = os.path.basename(self.filepath)

        if self.supports_range and self.total_size > 512 * 1024:
            threads = min(self.num_threads, max(1, self.total_size // (256 * 1024)))
            chunk_size = self.total_size // threads
            self.chunks = []
            for i in range(threads):
                start = i * chunk_size
                end = (self.total_size - 1) if i == threads - 1 else (start + chunk_size - 1)
                self.chunks.append((start, end, f"{self.filepath}.part{i}"))
        elif self.supports_range and self.total_size > 0:
            self.chunks = [(0, self.total_size - 1, f"{self.filepath}.part0")]
        else:
            self.chunks = [(0, -1, f"{self.filepath}.part0")]

        self.chunk_progress = [0] * len(self.chunks)
        return True

    def _download_chunk(self, idx):
        start, end, part_path = self.chunks[idx]
        expected_len = (end - start + 1) if end >= 0 else -1
        existing = os.path.getsize(part_path) if os.path.exists(part_path) else 0
        if not self.supports_range:
            existing = 0

        if expected_len > 0 and existing >= expected_len:
            self.chunk_progress[idx] = expected_len
            return

        self.chunk_progress[idx] = existing
        retries = 3

        requests = _get_requests()
        for attempt in range(retries):
            if self.pause_event.is_set() or self.stop_event.is_set() or self.cancel_event.is_set():
                return

            req_headers = self._get_headers()
            mode = "wb"
            if self.supports_range and end >= 0:
                current_start = start + self.chunk_progress[idx]
                req_headers["Range"] = f"bytes={current_start}-{end}"
                mode = "ab" if self.chunk_progress[idx] > 0 else "wb"

            try:
                with requests.get(self.url, headers=req_headers, stream=True, timeout=25) as resp:
                    if self.supports_range and resp.status_code not in (206, 200):
                        resp.raise_for_status()
                    elif not self.supports_range:
                        resp.raise_for_status()

                    if resp.status_code == 200 and self.supports_range and idx == 0:
                        mode = "wb"
                        self.chunk_progress[idx] = 0

                    with open(part_path, mode) as f:
                        for data in resp.iter_content(chunk_size=65536):
                            if self.pause_event.is_set() or self.stop_event.is_set() or self.cancel_event.is_set():
                                return
                            if data:
                                f.write(data)
                                self.chunk_progress[idx] += len(data)
                return
            except Exception as exc:
                if attempt == retries - 1:
                    raise exc
                time.sleep(1.5)

    def _merge_parts(self):
        self.status = "Merging..."
        if len(self.chunks) == 1:
            part_path = self.chunks[0][2]
            if os.path.exists(self.filepath):
                os.remove(self.filepath)
            os.replace(part_path, self.filepath)
            return

        with open(self.filepath, "wb") as outfile:
            for _, _, part_path in self.chunks:
                with open(part_path, "rb") as infile:
                    while True:
                        buf = infile.read(1024 * 1024)
                        if not buf:
                            break
                        outfile.write(buf)
        self._delete_temp_files()

    def _run(self, gen=None):
        if gen is None:
            gen = self._generation
        if self.engine == "ytdlp":
            self._run_ytdlp(gen)
            return

        try:
            if not self.chunks:
                is_direct = self._probe_http()
                if gen != self._generation:
                    return
                if not is_direct:
                    self._run_ytdlp(gen)
                    return

            if self.cancel_event.is_set():
                self.status = "Cancelled"
                self._delete_temp_files()
                return
            if self.stop_event.is_set():
                self.status = "Stopped"
                self.speed = 0.0
                self.eta = None
                return
            if self.pause_event.is_set():
                self.status = "Paused"
                return

            self.status = "Downloading"
            with ThreadPoolExecutor(max_workers=len(self.chunks)) as pool:
                futures = [pool.submit(self._download_chunk, i) for i in range(len(self.chunks))]
                for f in futures:
                    f.result()

            if gen != self._generation:
                return
            if self.cancel_event.is_set():
                self.status = "Cancelled"
                self._delete_temp_files()
                return
            if self.stop_event.is_set():
                self.status = "Stopped"
                self.speed = 0.0
                self.eta = None
                return
            if self.pause_event.is_set():
                self.status = "Paused"
                return

            self._merge_parts()
            if self.total_size < 0 and os.path.exists(self.filepath):
                self.total_size = os.path.getsize(self.filepath)
            self.status = "Completed"

        except Exception as e:
            if gen != self._generation:
                return
            if self.cancel_event.is_set():
                self.status = "Cancelled"
            elif self.stop_event.is_set():
                self.status = "Stopped"
                self.speed = 0.0
                self.eta = None
            elif self.pause_event.is_set():
                self.status = "Paused"
            else:
                self.status = "Error"
                self.error_msg = str(e)


def _create_app_icon_png(size=32):
    """Generate a crisp brown/blue/light-orange rounded-square download badge icon PNG in memory."""
    rows = []
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    radius = size * 0.22

    def in_rounded_rect(x, y):
        dx = max(abs(x - cx) - (size / 2.0 - radius - 1), 0.0)
        dy = max(abs(y - cy) - (size / 2.0 - radius - 1), 0.0)
        return (dx * dx + dy * dy) <= radius * radius

    for y in range(size):
        row = bytearray([0])  # filter type 0
        t = y / max(1, size - 1)
        for x in range(size):
            if not in_rounded_rect(x, y):
                row.extend((0, 0, 0, 0))
                continue

            nx = (x - cx) / (size * 0.5)
            ny = (y - cy) / (size * 0.5)
            is_chevron = (
                (-0.62 <= ny <= -0.22)
                and (abs(nx) <= 0.44)
                and (abs(ny + 0.44 - abs(nx) * 0.45) <= 0.08)
            )
            is_stem = abs(nx) <= 0.16 and (-0.28 <= ny <= 0.12)
            is_head = (0.04 <= ny <= 0.44) and (abs(nx) <= (0.46 - ny) * 1.15)
            is_tray = (0.54 <= ny <= 0.68) and (abs(nx) <= 0.54)
            if is_stem or is_head:
                # Sky-to-cobalt blue download arrow
                r = int(56 * (1 - t) + 29 * t)
                g = int(189 * (1 - t) + 78 * t)
                b = int(248 * (1 - t) + 216 * t)
                row.extend((r, g, b, 255))
            elif is_tray or is_chevron:
                # Warm light-orange accent chevron & tray
                row.extend((253, 186, 116, 255))
            else:
                # Rich warm brown squircle base
                r = int(92 * (1 - t) + 33 * t)
                g = int(58 * (1 - t) + 22 * t)
                b = int(38 * (1 - t) + 16 * t)
                row.extend((r, g, b, 255))
        rows.append(bytes(row))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"".join(rows), 9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


THEME = {
    "bg_root": "#1b120d",
    "bg_header": "#231914",
    "bg_sidebar": "#211712",
    "bg_table": "#241913",
    "bg_card": "#322219",
    "bg_strip": "#2a1c14",
    "bg_surface": "#4b3325",
    "bg_surface_hover": "#6b442d",
    "bg_input": "#140d09",
    "border_brown": "#6b442d",
    "border_warm": "#8b5a3c",
    "border_orange": "#fb923c",
    "blue_primary": "#2563eb",
    "blue_hover": "#1d4ed8",
    "blue_sky": "#38bdf8",
    "blue_soft": "#93c5fd",
    "orange_accent": "#fb923c",
    "orange_light": "#fdba74",
    "orange_pale": "#fed7aa",
    "orange_btn": "#c2410c",
    "orange_btn_hover": "#ea580c",
    "fg_primary": "#fef7ed",
    "fg_secondary": "#e2d3c5",
    "fg_muted": "#b8a190",
    "green_ok": "#4ade80",
    "green_bg": "#143321",
    "red_stop": "#991b1b",
    "red_stop_hover": "#b91c1c",
    "red_err": "#f87171",
}


class DownloadManagerApp:
    URL_PLACEHOLDER = "Paste any YouTube, Facebook, TikTok, or direct file link..."

    def __init__(self, root, initial_downloads=None):
        self.root = root
        self.root.title("Universal Download Manager")
        self.root.geometry("1260x800")
        self.root.minsize(1100, 680)
        self.root.configure(bg=THEME["bg_root"])

        self._icon_img = None
        self._header_logo_img = None
        self._set_app_icon()

        self.tasks = {}
        self.next_id = 1
        self.active_filter = "all"
        self._placeholder_active = False
        self._notified_completed_ids = set()
        self._completion_popups = []
        self._displayed_strip_task_id = None
        self._strip_box_visible = False
        self.default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        if not os.path.isdir(self.default_dir):
            self.default_dir = os.path.expanduser("~")

        self._setup_styles()
        self._build_ui()
        self._start_local_server()
        _prewarm_heavy_imports()
        self._ensure_bridge_registered_async()
        self._poll_ui()

        if initial_downloads:
            for item in initial_downloads:
                origin = str(item.get("origin", "")).strip()
                if origin and _save_known_origin(origin):
                    self._ensure_bridge_registered_async()
                u = item.get("url", "").strip()
                if u.startswith(("http://", "https://")):
                    self.root.after(
                        20,
                        lambda d=item: self.add_download_from_ext(
                            d.get("url", ""),
                            d.get("referer", ""),
                            bool(d.get("is_stream", False)),
                            d.get("quality") or None,
                        ),
                    )

    def _set_app_icon(self):
        logo_ico = _resolve_asset_path("logo.ico")
        if logo_ico and platform.system() == "Windows":
            try:
                self.root.iconbitmap(default=logo_ico)
                self._icon_img = True
                return
            except Exception:
                try:
                    self.root.iconbitmap(logo_ico)
                    self._icon_img = True
                    return
                except Exception:
                    pass
        try:
            if logo_ico:
                try:
                    from PIL import Image, ImageTk

                    with Image.open(logo_ico) as im:
                        rgba = im.convert("RGBA").resize((48, 48), Image.Resampling.LANCZOS)
                        self._icon_img = ImageTk.PhotoImage(rgba)
                        self.root.iconphoto(True, self._icon_img)
                        return
                except Exception:
                    pass
            self._icon_img = tk.PhotoImage(data=_create_app_icon_png(48))
            self.root.iconphoto(True, self._icon_img)
        except Exception:
            self._icon_img = None

    def _build_header_logo(self, parent):
        logo_ico = _resolve_asset_path("logo.ico")
        if logo_ico:
            try:
                from PIL import Image, ImageTk

                with Image.open(logo_ico) as im:
                    rgba = im.convert("RGBA").resize((42, 42), Image.Resampling.LANCZOS)
                    self._header_logo_img = ImageTk.PhotoImage(rgba)
                    lbl = tk.Label(parent, image=self._header_logo_img, bg=THEME["bg_header"], bd=0)
                    lbl.pack(side=tk.LEFT, padx=(0, 12))
                    return
            except Exception:
                pass

        # Vector canvas emblem matching assets/logo.svg (brown squircle + orange chevron/tray + blue arrow)
        canvas = tk.Canvas(
            parent, width=42, height=42, bg=THEME["bg_header"], highlightthickness=0, bd=0
        )
        canvas.pack(side=tk.LEFT, padx=(0, 12))
        s = 42.0 / 256.0
        # Rounded squircle base (brown with light-orange rim)
        canvas.create_rectangle(
            2, 2, 40, 40, fill="#3a251a", outline=THEME["orange_accent"], width=2
        )
        # Speed chevron (light orange)
        canvas.create_polygon(
            80 * s, 50 * s, 128 * s, 80 * s, 176 * s, 50 * s,
            176 * s, 70 * s, 128 * s, 100 * s, 80 * s, 70 * s,
            fill=THEME["orange_light"], outline="",
        )
        # Download arrow shaft + head (blue)
        canvas.create_rectangle(106 * s, 84 * s, 150 * s, 134 * s, fill=THEME["blue_sky"], outline="")
        canvas.create_polygon(
            68 * s, 122 * s, 188 * s, 122 * s, 128 * s, 184 * s,
            fill="#3b82f6", outline="",
        )
        # Receiver tray bar (light orange)
        canvas.create_rectangle(56 * s, 192 * s, 200 * s, 214 * s, fill=THEME["orange_accent"], outline="")

    def _setup_styles(self):
        style = ttk.Style()
        style.theme_use("clam")

        bg = THEME["bg_root"]
        card = THEME["bg_card"]
        sidebar = THEME["bg_sidebar"]
        fg = THEME["fg_primary"]

        style.configure("TFrame", background=bg)
        style.configure("Card.TFrame", background=card)
        style.configure("Sidebar.TFrame", background=sidebar)
        style.configure("TLabel", background=bg, foreground=fg, font=("Segoe UI", 10))
        style.configure("Card.TLabel", background=card, foreground=THEME["orange_pale"], font=("Segoe UI", 9, "bold"))
        style.configure("Muted.TLabel", background=bg, foreground=THEME["fg_muted"], font=("Segoe UI", 9))

        style.configure(
            "Primary.TButton", background=THEME["blue_primary"], foreground="#ffffff",
            font=("Segoe UI", 10, "bold"), padding=(16, 7), borderwidth=0, focusthickness=0,
        )
        style.map("Primary.TButton", background=[("active", THEME["blue_hover"])])

        style.configure(
            "Action.TButton", background=THEME["bg_surface"], foreground=fg,
            font=("Segoe UI", 9, "bold"), padding=(12, 6), borderwidth=0, focusthickness=0,
        )
        style.map("Action.TButton", background=[("active", THEME["bg_surface_hover"])])

        style.configure(
            "Resume.TButton", background=THEME["blue_primary"], foreground="#ffffff",
            font=("Segoe UI", 9, "bold"), padding=(13, 6), borderwidth=0, focusthickness=0,
        )
        style.map("Resume.TButton", background=[("active", THEME["blue_hover"])])

        style.configure(
            "Pause.TButton", background=THEME["orange_btn"], foreground="#ffedd5",
            font=("Segoe UI", 9, "bold"), padding=(13, 6), borderwidth=0, focusthickness=0,
        )
        style.map("Pause.TButton", background=[("active", THEME["orange_btn_hover"])])

        style.configure(
            "Stop.TButton", background=THEME["red_stop"], foreground="#fef2f2",
            font=("Segoe UI", 9, "bold"), padding=(14, 6), borderwidth=0, focusthickness=0,
        )
        style.map("Stop.TButton", background=[("active", THEME["red_stop_hover"])])

        style.configure(
            "Dark.TCombobox", fieldbackground=THEME["bg_input"], background=THEME["bg_surface"],
            foreground=fg, arrowcolor=THEME["orange_light"], bordercolor=THEME["border_brown"],
            lightcolor=THEME["border_brown"], darkcolor=THEME["border_brown"], padding=4,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", THEME["bg_input"])],
            foreground=[("readonly", fg)],
            selectbackground=[("readonly", THEME["bg_input"])],
            selectforeground=[("readonly", fg)],
        )

        style.configure(
            "Treeview", background=THEME["bg_table"], foreground=fg, fieldbackground=THEME["bg_table"],
            rowheight=32, font=("Segoe UI", 9), borderwidth=0,
        )
        style.configure(
            "Treeview.Heading", background=THEME["bg_card"], foreground=THEME["orange_light"],
            font=("Segoe UI", 9, "bold"), borderwidth=0, relief="flat", padding=(6, 7),
        )
        style.map("Treeview.Heading", background=[("active", THEME["bg_surface"])])
        style.map("Treeview", background=[("selected", THEME["blue_hover"])], foreground=[("selected", "#ffffff")])

        style.configure(
            "Dark.Vertical.TScrollbar", background=THEME["bg_surface"], troughcolor=THEME["bg_table"],
            bordercolor=THEME["bg_table"], arrowcolor=THEME["orange_light"],
        )

    def _build_ui(self):
        # -------- Top Header --------
        header = tk.Frame(self.root, bg=THEME["bg_header"], pady=10, padx=18)
        header.pack(fill=tk.X)
        tk.Frame(self.root, bg=THEME["border_orange"], height=2).pack(fill=tk.X)

        brand_left = tk.Frame(header, bg=THEME["bg_header"])
        brand_left.pack(side=tk.LEFT)

        self._build_header_logo(brand_left)

        title_col = tk.Frame(brand_left, bg=THEME["bg_header"])
        title_col.pack(side=tk.LEFT)
        tk.Label(
            title_col, text="Universal Download Manager",
            bg=THEME["bg_header"], fg=THEME["fg_primary"], font=("Segoe UI", 14, "bold"),
        ).pack(anchor=tk.W)
        tk.Label(
            title_col, text="Multi-Threaded Accelerator & Auto-Launch Video Engine",
            bg=THEME["bg_header"], fg=THEME["orange_light"], font=("Segoe UI", 8, "bold"),
        ).pack(anchor=tk.W)

        pills_right = tk.Frame(header, bg=THEME["bg_header"])
        pills_right.pack(side=tk.RIGHT)

        self.speed_pill = tk.Label(
            pills_right, text="↓ 0 B/s", bg=THEME["bg_card"], fg=THEME["blue_sky"],
            font=("Segoe UI", 9, "bold"), padx=10, pady=4,
            highlightthickness=1, highlightbackground=THEME["border_brown"],
        )
        self.speed_pill.pack(side=tk.LEFT, padx=(0, 8))

        self.active_pill = tk.Label(
            pills_right, text="0 Active", bg=THEME["bg_card"], fg=THEME["orange_light"],
            font=("Segoe UI", 9, "bold"), padx=10, pady=4,
            highlightthickness=1, highlightbackground=THEME["border_brown"],
        )
        self.active_pill.pack(side=tk.LEFT, padx=(0, 8))

        ffmpeg_ok = bool(find_ffmpeg_dir())
        ffmpeg_text = "● FFmpeg Ready" if ffmpeg_ok else "● FFmpeg Missing"
        ffmpeg_fg = THEME["green_ok"] if ffmpeg_ok else THEME["orange_accent"]
        tk.Label(
            pills_right, text=ffmpeg_text, bg=THEME["bg_card"], fg=ffmpeg_fg,
            font=("Segoe UI", 9, "bold"), padx=10, pady=4,
            highlightthickness=1, highlightbackground=THEME["border_brown"],
        ).pack(side=tk.LEFT, padx=(0, 8))

        tk.Label(
            pills_right, text="● Auto-Bridge Ready", bg="#172554", fg=THEME["blue_soft"],
            font=("Segoe UI", 9, "bold"), padx=10, pady=4,
            highlightthickness=1, highlightbackground=THEME["blue_primary"],
        ).pack(side=tk.LEFT)

        # -------- Input & Options Card --------
        card_outer = tk.Frame(self.root, bg=THEME["border_warm"], padx=1, pady=1)
        card_outer.pack(fill=tk.X, padx=16, pady=(12, 10))
        card = tk.Frame(card_outer, bg=THEME["bg_card"], padx=14, pady=12)
        card.pack(fill=tk.X)

        url_row = tk.Frame(card, bg=THEME["bg_card"])
        url_row.pack(fill=tk.X, pady=(0, 10))
        tk.Label(
            url_row, text="URL / Video", bg=THEME["bg_card"], fg=THEME["orange_pale"],
            font=("Segoe UI", 9, "bold"), width=11, anchor=tk.W,
        ).pack(side=tk.LEFT)

        self.url_border = tk.Frame(url_row, bg=THEME["border_brown"], padx=1, pady=1)
        self.url_border.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.url_var = tk.StringVar()
        self.url_entry = tk.Entry(
            self.url_border, textvariable=self.url_var, bg=THEME["bg_input"], fg=THEME["fg_primary"],
            insertbackground=THEME["blue_sky"], relief=tk.FLAT, font=("Segoe UI", 10),
        )
        self.url_entry.pack(fill=tk.X, ipady=6, padx=6, pady=1)
        self.url_entry.bind("<Return>", lambda e: self.add_download())
        self.url_entry.bind("<FocusIn>", self._on_url_focus_in)
        self.url_entry.bind("<FocusOut>", self._on_url_focus_out)
        self._show_url_placeholder()

        ttk.Button(url_row, text="📋 Paste", style="Action.TButton", command=self.paste_url).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(url_row, text="⚡ Download", style="Primary.TButton", command=self.add_download).pack(side=tk.LEFT)

        opt_row = tk.Frame(card, bg=THEME["bg_card"])
        opt_row.pack(fill=tk.X)
        tk.Label(
            opt_row, text="Save To", bg=THEME["bg_card"], fg=THEME["orange_pale"],
            font=("Segoe UI", 9, "bold"), width=11, anchor=tk.W,
        ).pack(side=tk.LEFT)

        dir_border = tk.Frame(opt_row, bg=THEME["border_brown"], padx=1, pady=1)
        dir_border.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.dir_var = tk.StringVar(value=self.default_dir)
        tk.Entry(
            dir_border, textvariable=self.dir_var, bg=THEME["bg_input"], fg=THEME["fg_secondary"],
            insertbackground=THEME["blue_sky"], relief=tk.FLAT, font=("Segoe UI", 9),
        ).pack(fill=tk.X, ipady=4, padx=6, pady=1)

        ttk.Button(opt_row, text="Browse", style="Action.TButton", command=self.browse_dir).pack(side=tk.LEFT, padx=(0, 14))

        tk.Label(opt_row, text="Quality", bg=THEME["bg_card"], fg=THEME["orange_pale"], font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 6))
        self.quality_var = tk.StringVar(value="Best MP4")
        ttk.Combobox(
            opt_row, textvariable=self.quality_var, style="Dark.TCombobox",
            values=["Best MP4", "1080p", "720p", "480p", "360p", "Audio (MP3)"],
            width=12, state="readonly",
        ).pack(side=tk.LEFT, padx=(0, 14))

        tk.Label(opt_row, text="Threads", bg=THEME["bg_card"], fg=THEME["orange_pale"], font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 6))
        self.threads_var = tk.StringVar(value="8")
        ttk.Combobox(
            opt_row, textvariable=self.threads_var, style="Dark.TCombobox",
            values=["1", "2", "4", "8", "16"], width=4, state="readonly",
        ).pack(side=tk.LEFT)

        # -------- Bottom Toolbar & Progress Detail Strip (packed BOTTOM first so never clipped) --------
        ctrl = tk.Frame(self.root, bg=THEME["bg_root"])
        ctrl.pack(side=tk.BOTTOM, fill=tk.X, padx=16, pady=(0, 14))

        ttk.Button(ctrl, text="▶ Resume", style="Resume.TButton", command=self.resume_selected).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(ctrl, text="⏸ Pause", style="Pause.TButton", command=self.pause_selected).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(ctrl, text="⏹ Stop", style="Stop.TButton", command=self.stop_selected).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(ctrl, text="🗑 Remove", style="Action.TButton", command=self.remove_selected).pack(side=tk.LEFT)

        ttk.Button(ctrl, text="📂 Open Folder", style="Action.TButton", command=self.open_folder).pack(side=tk.RIGHT)
        ttk.Button(ctrl, text="🧹 Clear Done", style="Action.TButton", command=self.clear_completed).pack(side=tk.RIGHT, padx=(0, 6))
        ttk.Button(ctrl, text="⏹ Stop All", style="Action.TButton", command=self.stop_all).pack(side=tk.RIGHT, padx=(0, 6))

        prog_outer = tk.Frame(self.root, bg=THEME["border_brown"], padx=1, pady=1)
        prog_outer.pack(side=tk.BOTTOM, fill=tk.X, padx=16, pady=(0, 8))
        prog_frame = tk.Frame(prog_outer, bg=THEME["bg_strip"], padx=12, pady=8)
        prog_frame.pack(fill=tk.X)

        top_prog = tk.Frame(prog_frame, bg=THEME["bg_strip"])
        top_prog.pack(fill=tk.X, pady=(0, 6))
        self.selected_label = tk.Label(
            top_prog,
            text="Ready — Paste a URL above or click 480p / 720p in your browser popup.",
            bg=THEME["bg_strip"], fg=THEME["fg_primary"], font=("Segoe UI", 9, "bold"), anchor=tk.W,
        )
        self.selected_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        # Live speed readout + side-by-side Pause/Resume button (shown when active/paused)
        self.strip_speed_box = tk.Frame(top_prog, bg=THEME["bg_strip"])
        self.strip_speed_label = tk.Label(
            self.strip_speed_box, text="⚡ 0 B/s",
            bg=THEME["bg_input"], fg=THEME["blue_sky"],
            font=("Segoe UI", 9, "bold"), padx=10, pady=3,
            highlightthickness=1, highlightbackground=THEME["border_brown"],
        )
        self.strip_speed_label.pack(side=tk.LEFT)

        self.strip_pause_btn = tk.Button(
            self.strip_speed_box, text="⏸ Pause",
            bg=THEME["orange_btn"], fg="#ffedd5",
            activebackground=THEME["orange_btn_hover"], activeforeground="#ffffff",
            font=("Segoe UI", 9, "bold"), relief=tk.FLAT, bd=0,
            padx=11, pady=3, cursor="hand2",
            command=self._toggle_strip_pause_resume,
        )
        self.strip_pause_btn.pack(side=tk.LEFT, padx=(6, 0))

        self.selected_meta_label = tk.Label(
            top_prog, text="", bg=THEME["bg_strip"], fg=THEME["orange_light"], font=("Segoe UI", 9), anchor=tk.E,
        )
        self.selected_meta_label.pack(side=tk.RIGHT)

        self.prog_canvas = tk.Canvas(
            prog_frame, height=20, bg=THEME["bg_input"], highlightthickness=1, highlightbackground=THEME["border_brown"]
        )
        self.prog_canvas.pack(fill=tk.X)
        self._last_prog = (0.0, THEME["blue_primary"], "0.0%")
        self.prog_canvas.bind("<Configure>", lambda e: self._draw_progress(*self._last_prog))

        # -------- Main Split: Sidebar + Queue Table --------
        body = tk.Frame(self.root, bg=THEME["bg_root"])
        body.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 8))

        sidebar_border = tk.Frame(body, bg=THEME["border_brown"], padx=1, pady=1)
        sidebar_border.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))
        sidebar = tk.Frame(sidebar_border, bg=THEME["bg_sidebar"], width=245, padx=8, pady=8)
        sidebar.pack(fill=tk.BOTH, expand=True)
        sidebar.pack_propagate(False)

        tk.Label(
            sidebar, text="CATEGORIES", bg=THEME["bg_sidebar"], fg=THEME["orange_light"],
            font=("Segoe UI", 8, "bold"), anchor=tk.W,
        ).pack(fill=tk.X, padx=6, pady=(0, 4))

        self.filter_buttons = {}
        categories = [
            ("all", "📥  All Downloads"),
            ("active", "⚡  Active"),
            ("video", "🎬  Videos"),
            ("direct", "📄  Direct Files"),
            ("completed", "✅  Completed"),
            ("stopped", "⏹  Stopped / Paused"),
        ]
        for key, label in categories:
            btn = tk.Button(
                sidebar, text=f"{label} (0)", anchor=tk.W, relief=tk.FLAT, bd=0,
                font=("Segoe UI", 9, "bold"), padx=10, pady=5, cursor="hand2",
                command=lambda k=key: self.set_filter(k),
            )
            btn.pack(fill=tk.X, pady=1)
            self.filter_buttons[key] = (btn, label)

        self._style_filter_buttons()

        ttk.Button(
            sidebar, text="⚙ Install / Bridge", style="Action.TButton",
            command=self.install_bridge_ui,
        ).pack(fill=tk.X, side=tk.BOTTOM)
        tk.Label(
            sidebar, text="Auto-opens from browser", bg=THEME["bg_sidebar"], fg=THEME["fg_muted"],
            font=("Segoe UI", 8),
        ).pack(side=tk.BOTTOM, pady=(0, 4))
        tk.Frame(sidebar, bg=THEME["border_brown"], height=1).pack(fill=tk.X, side=tk.BOTTOM, pady=(4, 6))

        table_border = tk.Frame(body, bg=THEME["border_brown"], padx=1, pady=1)
        table_border.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        table_frame = tk.Frame(table_border, bg=THEME["bg_table"])
        table_frame.pack(fill=tk.BOTH, expand=True)

        columns = ("file", "engine", "size", "progress", "speed", "eta", "status")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse", height=8)
        headers = [
            ("file", "File Name", 250, tk.W),
            ("engine", "Quality / Type", 125, tk.CENTER),
            ("size", "Size", 155, tk.CENTER),
            ("progress", "Progress", 85, tk.CENTER),
            ("speed", "Speed", 100, tk.CENTER),
            ("eta", "ETA", 70, tk.CENTER),
            ("status", "Status", 130, tk.CENTER),
        ]
        for col, text, width, anchor in headers:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor=anchor)

        self.tree.tag_configure("downloading", foreground=THEME["blue_sky"])
        self.tree.tag_configure("completed", foreground=THEME["green_ok"])
        self.tree.tag_configure("paused", foreground=THEME["orange_light"])
        self.tree.tag_configure("stopped", foreground=THEME["fg_muted"])
        self.tree.tag_configure("error", foreground=THEME["red_err"])

        scrollbar = ttk.Scrollbar(
            table_frame, orient=tk.VERTICAL, command=self.tree.yview, style="Dark.Vertical.TScrollbar"
        )
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<Double-1>", lambda e: self.open_selected_file())
        self.tree.bind("<Button-3>", self._show_context_menu)
        self.tree.bind("<Delete>", lambda e: self.remove_selected())

        self.context_menu = tk.Menu(
            self.root, tearoff=0, bg=THEME["bg_card"], fg=THEME["fg_primary"],
            activebackground=THEME["blue_primary"], activeforeground="#ffffff",
            font=("Segoe UI", 9),
        )
        self.context_menu.add_command(label="▶  Resume / Restart", command=self.resume_selected)
        self.context_menu.add_command(label="⏸  Pause", command=self.pause_selected)
        self.context_menu.add_command(label="⏹  Stop Download", command=self.stop_selected)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="📂  Open Folder", command=self.open_folder)
        self.context_menu.add_command(label="🔗  Copy Download URL", command=self.copy_selected_url)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="🗑  Remove from Queue", command=self.remove_selected)

    def _show_url_placeholder(self):
        if not self.url_var.get():
            self._placeholder_active = True
            self.url_entry.configure(fg=THEME["fg_muted"])
            self.url_var.set(self.URL_PLACEHOLDER)

    def _clear_url_placeholder(self):
        if self._placeholder_active:
            self._placeholder_active = False
            self.url_var.set("")
            self.url_entry.configure(fg=THEME["fg_primary"])

    def _on_url_focus_in(self, _event=None):
        self.url_border.configure(bg=THEME["border_orange"])
        self._clear_url_placeholder()

    def _on_url_focus_out(self, _event=None):
        self.url_border.configure(bg=THEME["border_brown"])
        if not self.url_var.get().strip():
            self._show_url_placeholder()

    def _style_filter_buttons(self):
        for key, (btn, _) in self.filter_buttons.items():
            if key == self.active_filter:
                btn.configure(
                    bg=THEME["blue_primary"], fg="#ffffff",
                    activebackground=THEME["blue_hover"], activeforeground="#ffffff",
                )
            else:
                btn.configure(
                    bg=THEME["bg_sidebar"], fg=THEME["fg_secondary"],
                    activebackground=THEME["bg_card"], activeforeground=THEME["orange_light"],
                )

    def set_filter(self, filter_key):
        self.active_filter = filter_key
        self._style_filter_buttons()
        self._apply_filter()

    def _task_matches_filter(self, task, key):
        if key == "all":
            return True
        if key == "active":
            return task.status not in ("Completed", "Paused", "Stopped", "Cancelled", "Error")
        if key == "video":
            return task.engine == "ytdlp"
        if key == "direct":
            return task.engine == "http"
        if key == "completed":
            return task.status == "Completed"
        if key == "stopped":
            return task.status in ("Paused", "Stopped", "Cancelled", "Error")
        return True

    def _apply_filter(self):
        ordered_ids = sorted(self.tasks.keys(), key=lambda x: int(x))
        pos = 0
        for tid in ordered_ids:
            task = self.tasks[tid]
            if self._task_matches_filter(task, self.active_filter):
                self.tree.reattach(tid, "", pos)
                pos += 1
            else:
                self.tree.detach(tid)

    def _draw_progress(self, pct, color, label_text):
        self._last_prog = (pct, color, label_text)
        c = self.prog_canvas
        w = max(2, c.winfo_width())
        h = max(2, c.winfo_height())
        c.delete("all")
        fill_w = int((max(0.0, min(100.0, pct)) / 100.0) * w)
        if fill_w > 0:
            c.create_rectangle(0, 0, fill_w, h, fill=color, width=0)
        c.create_text(w // 2, h // 2, text=label_text, fill=THEME["fg_primary"], font=("Segoe UI", 8, "bold"))

    def _is_strip_active_status(self, status):
        return status not in ("Completed", "Stopped", "Cancelled", "Error")

    def _toggle_strip_pause_resume(self):
        tid = self._displayed_strip_task_id
        task = self.tasks.get(tid) if tid else self._get_selected_task()
        if not task:
            return
        if task.status == "Paused":
            task.resume()
        elif task.status not in ("Completed", "Stopped", "Cancelled", "Error", "Pausing..."):
            task.pause()

    def _update_strip_controls(self, task):
        if not task or not self._is_strip_active_status(task.status):
            self._displayed_strip_task_id = None
            if self._strip_box_visible:
                self.strip_speed_box.pack_forget()
                self._strip_box_visible = False
            return

        self._displayed_strip_task_id = task.task_id
        if not self._strip_box_visible:
            self.strip_speed_box.pack(side=tk.RIGHT, padx=(10, 0), before=self.selected_meta_label)
            self._strip_box_visible = True

        if task.status == "Paused":
            self.strip_speed_label.config(text="⏸ Paused", fg=THEME["orange_light"])
            self.strip_pause_btn.config(
                text="▶ Resume", bg=THEME["blue_primary"], fg="#ffffff",
                activebackground=THEME["blue_hover"], activeforeground="#ffffff",
                state=tk.NORMAL,
            )
        elif task.status == "Pausing...":
            self.strip_speed_label.config(text="⏸ Pausing...", fg=THEME["orange_accent"])
            self.strip_pause_btn.config(
                text="▶ Resume", bg=THEME["blue_primary"], fg="#ffffff",
                activebackground=THEME["blue_hover"], activeforeground="#ffffff",
                state=tk.DISABLED,
            )
        else:
            speed_txt = f"⚡ {format_bytes(task.speed)}/s" if task.speed > 0 else "⚡ 0 B/s"
            self.strip_speed_label.config(text=speed_txt, fg=THEME["blue_sky"])
            self.strip_pause_btn.config(
                text="⏸ Pause", bg=THEME["orange_btn"], fg="#ffedd5",
                activebackground=THEME["orange_btn_hover"], activeforeground="#ffffff",
                state=tk.NORMAL,
            )

    def _show_context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
            self.context_menu.tk_popup(event.x_root, event.y_root)

    def copy_selected_url(self):
        task = self._get_selected_task()
        if task:
            self.root.clipboard_clear()
            self.root.clipboard_append(task.url)

    def paste_url(self):
        try:
            clip = self.root.clipboard_get().strip()
            if clip:
                self._clear_url_placeholder()
                self.url_var.set(clip)
                self.url_entry.focus_set()
        except tk.TclError:
            pass

    def browse_dir(self):
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get())
        if chosen:
            self.dir_var.set(chosen)

    def _create_task(self, url, referer="", force_ytdlp=False, quality=None):
        save_dir = self.dir_var.get().strip()
        if not os.path.isdir(save_dir):
            save_dir = self.default_dir

        tid = str(self.next_id)
        self.next_id += 1

        task = DownloadTask(
            tid, url, save_dir,
            num_threads=int(self.threads_var.get()),
            quality=quality if quality else self.quality_var.get(),
            referer=referer,
            force_ytdlp=force_ytdlp,
        )
        self.tasks[tid] = task
        self.tree.insert("", tk.END, iid=tid, values=(task.filename, "Auto", "--", "0.0%", "--", "--:--", task.status))
        self._apply_filter()
        if self._task_matches_filter(task, self.active_filter):
            self.tree.selection_set(tid)
        task.start()

    def add_download(self):
        if self._placeholder_active:
            url = ""
        else:
            url = self.url_var.get().strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showwarning("Invalid URL", "Please enter a valid http:// or https:// URL.")
            return
        self.url_var.set("")
        self._show_url_placeholder()
        self._create_task(url)

    def focus_window(self):
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.attributes("-topmost", True)
            self.root.after(150, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except tk.TclError:
            pass

    def _ensure_bridge_registered_async(self):
        def _reg():
            try:
                register_browser_bridge()
            except Exception:
                pass

        threading.Thread(target=_reg, daemon=True).start()

    def install_bridge_ui(self):
        try:
            exe_path, install_dir, origins = install_to_pc()
            messagebox.showinfo(
                "Installed & Registered",
                f"Universal Download Manager is installed and browser auto-launch is active.\n\n"
                f"App Path:\n{exe_path}\n\n"
                f"Registered Extension Origins: {len(origins)} + Firefox\n"
                f"Shortcuts created on Desktop & Start Menu.",
            )
        except Exception as exc:
            messagebox.showerror("Install Error", f"Failed to install/register bridge:\n{exc}")

    def add_download_from_ext(self, url, referer="", is_stream=False, quality=None):
        self._create_task(url, referer=referer, force_ytdlp=is_stream, quality=quality)
        self.focus_window()

    def _start_local_server(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            def do_OPTIONS(self):
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()

            def do_GET(self):
                if self.path == "/health":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok"}')
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if self.path == "/focus":
                    app.root.after(0, app.focus_window)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok"}')
                    return

                if self.path == "/download":
                    length = int(self.headers.get("Content-Length", 0))
                    body = self.rfile.read(length)
                    try:
                        data = json.loads(body.decode("utf-8"))
                        origin = str(data.get("origin", "")).strip()
                        if origin and _save_known_origin(origin):
                            app._ensure_bridge_registered_async()

                        url = data.get("url", "").strip()
                        referer = data.get("referer", "").strip()
                        is_stream = bool(data.get("is_stream", False))
                        quality = data.get("quality", "").strip() or None
                        if url.startswith(("http://", "https://")):
                            app.root.after(
                                0,
                                lambda u=url, r=referer, s=is_stream, q=quality: app.add_download_from_ext(u, r, s, q),
                            )
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Access-Control-Allow-Origin", "*")
                            self.end_headers()
                            self.wfile.write(b'{"status":"ok"}')
                            return
                    except Exception:
                        pass
                self.send_response(400)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        def serve():
            try:
                HTTPServer((BRIDGE_HOST, BRIDGE_PORT), Handler).serve_forever()
            except OSError:
                pass

        threading.Thread(target=serve, daemon=True).start()

    def _get_selected_task(self):
        sel = self.tree.selection()
        return self.tasks.get(sel[0]) if sel else None

    def pause_selected(self):
        task = self._get_selected_task()
        if task:
            task.pause()

    def stop_selected(self):
        task = self._get_selected_task()
        if task:
            task.stop()

    def stop_all(self):
        for task in self.tasks.values():
            if task.status not in ("Completed", "Cancelled", "Stopped"):
                task.stop()

    def resume_selected(self):
        task = self._get_selected_task()
        if task:
            task.resume()

    def remove_selected(self):
        task = self._get_selected_task()
        if not task:
            return
        if task.status not in ("Completed", "Cancelled", "Stopped", "Error"):
            task.cancel()
        else:
            task._delete_temp_files()
        self.tree.delete(task.task_id)
        del self.tasks[task.task_id]

    def clear_completed(self):
        for tid in list(self.tasks.keys()):
            if self.tasks[tid].status == "Completed":
                self.tree.delete(tid)
                del self.tasks[tid]

    def _open_file_path(self, filepath, fallback_dir):
        if filepath and os.path.exists(filepath):
            system = platform.system()
            try:
                if system == "Windows":
                    os.startfile(filepath)
                    return
                if system == "Darwin":
                    subprocess.Popen(["open", filepath])
                    return
                subprocess.Popen(["xdg-open", filepath])
                return
            except Exception:
                pass
        self._open_folder_path(filepath, fallback_dir)

    def _open_folder_path(self, filepath, fallback_dir):
        target_dir = fallback_dir if (fallback_dir and os.path.isdir(fallback_dir)) else self.default_dir
        system = platform.system()
        try:
            if system == "Windows":
                if filepath and os.path.exists(filepath):
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(filepath)])
                else:
                    os.startfile(target_dir)
            elif system == "Darwin":
                subprocess.Popen(["open", target_dir])
            else:
                subprocess.Popen(["xdg-open", target_dir])
        except Exception as e:
            messagebox.showerror("Error", f"Could not open folder:\n{e}")

    def open_selected_file(self):
        task = self._get_selected_task()
        if task and task.status == "Completed":
            self._open_file_path(task.filepath, task.save_dir)
        else:
            self.open_folder()

    def open_folder(self):
        task = self._get_selected_task()
        filepath = task.filepath if (task and task.status == "Completed") else ""
        target_dir = task.save_dir if task else self.dir_var.get()
        self._open_folder_path(filepath, target_dir)

    def _task_type_label(self, task):
        ext = os.path.splitext(task.filename or "")[1].lstrip(".").upper()
        if task.engine == "ytdlp":
            base = f"Video · {task.quality}"
            return f"{base} ({ext})" if ext else base
        if task.engine == "http":
            return f"Direct File ({ext})" if ext else "Direct File"
        return f"File ({ext})" if ext else "Download"

    def _show_completion_popup(self, task):
        try:
            win = tk.Toplevel(self.root)
        except tk.TclError:
            return

        win.withdraw()
        win.title("Download Complete")
        win.configure(bg=THEME["border_orange"])
        win.resizable(False, False)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass

        self._completion_popups = [p for p in self._completion_popups if p.winfo_exists()]
        stack_idx = len(self._completion_popups)
        self._completion_popups.append(win)

        def close_popup():
            if win in self._completion_popups:
                self._completion_popups.remove(win)
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass

        win.protocol("WM_DELETE_WINDOW", close_popup)

        full_path = task.filepath or os.path.join(task.save_dir, task.filename)
        size_val = task.total_size if task.total_size >= 0 else task.get_downloaded()
        size_text = format_bytes(size_val)
        type_text = self._task_type_label(task)

        container = tk.Frame(win, bg=THEME["bg_card"], padx=1, pady=1)
        container.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)

        # Header
        hdr = tk.Frame(container, bg=THEME["bg_header"], padx=14, pady=10)
        hdr.pack(fill=tk.X)
        tk.Label(
            hdr, text="✅", bg=THEME["blue_primary"], fg="#ffffff",
            font=("Segoe UI", 10, "bold"), padx=6, pady=2,
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            hdr, text="Download Complete", bg=THEME["bg_header"], fg=THEME["fg_primary"],
            font=("Segoe UI", 11, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            hdr, text="SAVED", bg=THEME["bg_surface"], fg=THEME["orange_light"],
            font=("Segoe UI", 7, "bold"), padx=6, pady=2,
        ).pack(side=tk.LEFT, padx=(8, 0))
        tk.Button(
            hdr, text="✕", bg=THEME["bg_header"], fg=THEME["fg_muted"],
            activebackground=THEME["bg_surface"], activeforeground=THEME["fg_primary"],
            font=("Segoe UI", 10, "bold"), relief=tk.FLAT, bd=0, cursor="hand2",
            command=close_popup,
        ).pack(side=tk.RIGHT)

        tk.Frame(container, bg=THEME["border_orange"], height=1).pack(fill=tk.X)

        # Body
        body = tk.Frame(container, bg=THEME["bg_card"], padx=14, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            body, text=task.filename, bg=THEME["bg_card"], fg=THEME["fg_primary"],
            font=("Segoe UI", 10, "bold"), anchor=tk.W, justify=tk.LEFT, wraplength=400,
        ).pack(fill=tk.X, pady=(0, 8))

        info_row = tk.Frame(body, bg=THEME["bg_card"])
        info_row.pack(fill=tk.X, pady=(0, 10))
        tk.Label(
            info_row, text=f"Type: {type_text}", bg=THEME["bg_input"], fg=THEME["blue_soft"],
            font=("Segoe UI", 8, "bold"), padx=8, pady=3,
            highlightthickness=1, highlightbackground=THEME["border_brown"],
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            info_row, text=f"Size: {size_text}", bg=THEME["bg_input"], fg=THEME["orange_light"],
            font=("Segoe UI", 8, "bold"), padx=8, pady=3,
            highlightthickness=1, highlightbackground=THEME["border_brown"],
        ).pack(side=tk.LEFT)

        tk.Label(
            body, text="Saved Location", bg=THEME["bg_card"], fg=THEME["orange_pale"],
            font=("Segoe UI", 8, "bold"), anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 4))

        path_border = tk.Frame(body, bg=THEME["border_brown"], padx=1, pady=1)
        path_border.pack(fill=tk.X, pady=(0, 12))
        path_entry = tk.Entry(
            path_border, bg=THEME["bg_input"], fg=THEME["orange_light"],
            readonlybackground=THEME["bg_input"], relief=tk.FLAT,
            font=("Segoe UI", 9), width=52,
        )
        path_entry.insert(0, full_path)
        path_entry.configure(state="readonly")
        path_entry.pack(fill=tk.X, ipady=4, padx=6, pady=1)

        btn_row = tk.Frame(body, bg=THEME["bg_card"])
        btn_row.pack(fill=tk.X)
        tk.Button(
            btn_row, text="▶  Open File", bg=THEME["blue_primary"], fg="#ffffff",
            activebackground=THEME["blue_hover"], activeforeground="#ffffff",
            font=("Segoe UI", 9, "bold"), relief=tk.FLAT, bd=0, padx=14, pady=6, cursor="hand2",
            command=lambda p=full_path, d=task.save_dir: self._open_file_path(p, d),
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Button(
            btn_row, text="📂  Open Folder", bg=THEME["bg_surface"], fg=THEME["orange_light"],
            activebackground=THEME["bg_surface_hover"], activeforeground="#ffffff",
            font=("Segoe UI", 9, "bold"), relief=tk.FLAT, bd=0, padx=14, pady=6, cursor="hand2",
            command=lambda p=full_path, d=task.save_dir: self._open_folder_path(p, d),
        ).pack(side=tk.LEFT)
        tk.Button(
            btn_row, text="Close", bg=THEME["bg_header"], fg=THEME["fg_secondary"],
            activebackground=THEME["bg_surface"], activeforeground=THEME["fg_primary"],
            font=("Segoe UI", 9, "bold"), relief=tk.FLAT, bd=0, padx=14, pady=6, cursor="hand2",
            command=close_popup,
        ).pack(side=tk.RIGHT)

        win.update_idletasks()
        w = max(430, win.winfo_reqwidth())
        h = win.winfo_reqheight()
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        x = max(20, sw - w - 24)
        y = max(20, sh - h - 64 - (stack_idx * 32))
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.deiconify()
        win.lift()

    def _status_tag_and_color(self, status):
        if status == "Completed":
            return "completed", "#22c55e"
        if status == "Paused":
            return "paused", THEME["orange_accent"]
        if status in ("Stopped", "Cancelled"):
            return "stopped", THEME["border_warm"]
        if status == "Error":
            return "error", "#ef4444"
        return "downloading", THEME["blue_primary"]

    def _poll_ui(self):
        selected_id = self.tree.selection()[0] if self.tree.selection() else None
        total_speed = 0.0
        counts = {k: 0 for k in self.filter_buttons}
        fallback_active_task = None
        selected_render = None

        for tid, task in list(self.tasks.items()):
            task.update_speed_and_eta()
            downloaded = task.get_downloaded()
            pct = task.get_progress_percent()

            if task.status == "Downloading":
                total_speed += max(0.0, task.speed)

            if fallback_active_task is None and self._is_strip_active_status(task.status):
                fallback_active_task = (task, pct, self._status_tag_and_color(task.status)[1])

            for key in counts:
                if self._task_matches_filter(task, key):
                    counts[key] += 1

            if task.engine == "ytdlp":
                engine_label = f"Video · {task.quality}"
            elif task.engine == "http":
                engine_label = "Direct"
            else:
                engine_label = "Auto"

            size_str = f"{format_bytes(downloaded)} / {format_bytes(task.total_size)}" if task.total_size > 0 else format_bytes(downloaded)
            speed_str = f"{format_bytes(task.speed)}/s" if (task.status == "Downloading" and task.speed > 0) else "--"
            eta_str = format_eta(task.eta) if task.status == "Downloading" else "--:--"
            status_str = f"Error: {task.error_msg[:24]}" if task.status == "Error" else task.status
            tag, bar_color = self._status_tag_and_color(task.status)

            self.tree.item(
                tid,
                values=(task.filename, engine_label, size_str, f"{pct:.1f}%", speed_str, eta_str, status_str),
                tags=(tag,),
            )

            if task.status == "Completed" and tid not in self._notified_completed_ids:
                self._notified_completed_ids.add(tid)
                self._show_completion_popup(task)

            if tid == selected_id:
                selected_render = (task, engine_label, speed_str, status_str, pct, bar_color)

        for key, (btn, base_label) in self.filter_buttons.items():
            btn.config(text=f"{base_label} ({counts[key]})")

        self.speed_pill.config(text=f"↓ {format_bytes(total_speed)}/s")
        self.active_pill.config(text=f"{counts['active']} Active")

        if selected_render is not None:
            task, engine_label, speed_str, status_str, pct, bar_color = selected_render
            detail = f"Error: {task.error_msg}" if (task.status == "Error" and task.error_msg) else task.filename
            self.selected_label.config(text=detail)
            self.selected_meta_label.config(text=f"{engine_label}  •  {status_str}")
            self._draw_progress(pct, bar_color, f"{pct:.1f}% — {status_str}")
            self._update_strip_controls(task)
        elif fallback_active_task is not None:
            task, pct, bar_color = fallback_active_task
            engine_label = f"Video · {task.quality}" if task.engine == "ytdlp" else ("Direct" if task.engine == "http" else "Auto")
            self.selected_label.config(text=task.filename)
            self.selected_meta_label.config(text=f"{engine_label}  •  {task.status}")
            self._draw_progress(pct, bar_color, f"{pct:.1f}% — {task.status}")
            self._update_strip_controls(task)
        else:
            self.selected_label.config(text="Ready — Paste a URL above or click 480p / 720p in your browser popup.")
            self.selected_meta_label.config(text="")
            self._draw_progress(0.0, THEME["blue_primary"], "Idle")
            self._update_strip_controls(None)

        self.root.after(250, self._poll_ui)


def _parse_cli_args(argv):
    install_mode = False
    silent_mode = False
    launched_by_host = False
    downloads = []

    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--install":
            install_mode = True
        elif arg == "--silent":
            silent_mode = True
        elif arg == "--launched-by-host":
            launched_by_host = True
        elif arg == "--enqueue-b64" and i + 1 < len(argv):
            i += 1
            try:
                downloads.append(_decode_b64_payload(argv[i]))
            except Exception:
                pass
        elif arg.lower().startswith("fastidm://"):
            try:
                parsed = _parse_protocol_url(arg)
                if parsed:
                    downloads.append(parsed)
            except Exception:
                pass
        elif arg == "--url" and i + 1 < len(argv):
            i += 1
            downloads.append({"url": argv[i], "referer": "", "is_stream": False, "quality": ""})
        i += 1

    return install_mode, silent_mode, launched_by_host, downloads


if __name__ == "__main__":
    if platform.system() == "Windows":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    install_mode, silent_mode, launched_by_host, cli_downloads = _parse_cli_args(sys.argv)

    if install_mode:
        exe_path, install_dir, origins = install_to_pc()
        if not silent_mode:
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo(
                "Fast IDM Installed",
                f"Installed to:\n{exe_path}\n\n"
                f"Browser auto-launch bridge registered ({len(origins)} Chromium origin(s) + Firefox).",
            )
            r.destroy()
        else:
            print(f"Installed: {exe_path}")
            print(f"Dir: {install_dir}")
            print(f"Chromium origins: {origins}")
        sys.exit(0)

    # Single-instance forwarding if another instance is already running
    if not launched_by_host and _is_running_app_alive():
        if cli_downloads:
            for item in cli_downloads:
                _post_to_running_app("/download", item, timeout=1.5)
        else:
            _post_to_running_app("/focus", {}, timeout=1.0)
        sys.exit(0)

    root = tk.Tk()
    app = DownloadManagerApp(root, initial_downloads=cli_downloads)
    root.mainloop()