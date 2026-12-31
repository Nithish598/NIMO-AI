
from __future__ import annotations

import asyncio
import concurrent.futures
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

from playwright.async_api import (
    async_playwright,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeout,
)
_OS = platform.system()   # "Windows" | "Darwin" | "Linux"

def _normalize_url(url: str) -> str:
    """
    Bare words like "instagram" → "https://instagram.com"
    Domains like "instagram.com" → "https://instagram.com"
    Full URLs pass through unchanged.
    """
    url = url.strip()
    if not url:
        return "about:blank"
    if "://" in url:
        return url
    # No dot at all → assume .com  (e.g. "instagram" → "instagram.com")
    if "." not in url:
        url = url + ".com"
    return "https://" + url


def _user_agent() -> str:
    if _OS == "Windows":
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    if _OS == "Darwin":
        return (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    return (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )


def _real_profile_dir(browser: str) -> str:
    home  = Path.home()
    local = os.environ.get("LOCALAPPDATA", "")
    roam  = os.environ.get("APPDATA", "")

    candidates: list[Path] = []

    if _OS == "Windows":
        m = {
            "chrome":   [Path(local) / "Google"          / "Chrome"          / "User Data"],
            "edge":     [Path(local) / "Microsoft"        / "Edge"            / "User Data"],
            "brave":    [Path(local) / "BraveSoftware"    / "Brave-Browser"   / "User Data"],
            "vivaldi":  [Path(local) / "Vivaldi"          / "User Data"],
            "opera":    [Path(roam)  / "Opera Software"   / "Opera Stable",
                         Path(local) / "Opera Software"   / "Opera Stable"],
            "operagx":  [Path(roam)  / "Opera Software"   / "Opera GX Stable",
                         Path(local) / "Opera Software"   / "Opera GX Stable"],
        }
        candidates = m.get(browser, [])

    elif _OS == "Darwin":
        lib = home / "Library" / "Application Support"
        m = {
            "chrome":   [lib / "Google"             / "Chrome"],
            "edge":     [lib / "Microsoft Edge"],
            "brave":    [lib / "BraveSoftware"       / "Brave-Browser"],
            "vivaldi":  [lib / "Vivaldi"],
            "opera":    [lib / "com.operasoftware.Opera"],
            "operagx":  [lib / "com.operasoftware.OperaGX"],
        }
        candidates = m.get(browser, [])

    elif _OS == "Linux":
        cfg = home / ".config"
        m = {
            "chrome":   [cfg / "google-chrome", cfg / "chromium"],
            "edge":     [cfg / "microsoft-edge"],
            "brave":    [cfg / "BraveSoftware" / "Brave-Browser"],
            "vivaldi":  [cfg / "vivaldi"],
            "opera":    [cfg / "opera"],
            "operagx":  [cfg / "opera-gx"],
        }
        candidates = m.get(browser, [])

    for p in candidates:
        if p.exists():
            print(f"[Browser] ✅ Real profile found for {browser}: {p}")
            return str(p)

    fallback = home / ".jarvis_profiles" / browser
    fallback.mkdir(parents=True, exist_ok=True)
    print(f"[Browser] ⚠️  Real profile not found for {browser}, using: {fallback}")
    return str(fallback)

def _firefox_profile_dir() -> Optional[str]:
    home = Path.home()

    if _OS == "Windows":
        base = Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox"
    elif _OS == "Darwin":
        base = home / "Library" / "Application Support" / "Firefox"
    else:
        base = home / ".mozilla" / "firefox"

    ini = base / "profiles.ini"
    if not ini.exists():
        return None

    current: dict[str, str] = {}
    default_path: Optional[str] = None

    for line in ini.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line.startswith("["):
            p = current.get("Path", "")
            if p and current.get("Default") == "1":
                is_rel = current.get("IsRelative", "1") == "1"
                default_path = str(base / p) if is_rel else p
            current = {}
        elif "=" in line:
            k, _, v = line.partition("=")
            current[k.strip()] = v.strip()

    p = current.get("Path", "")
    if p and current.get("Default") == "1":
        is_rel = current.get("IsRelative", "1") == "1"
        default_path = str(base / p) if is_rel else p

    if default_path and Path(default_path).exists():
        print(f"[Browser] Firefox real profile: {default_path}")
        return default_path
    return None

def _find_opera_windows() -> Optional[str]:
    local  = os.environ.get("LOCALAPPDATA", "")
    prog   = os.environ.get("PROGRAMFILES", "")
    prog86 = os.environ.get("PROGRAMFILES(X86)", "")

    candidates = [
        Path(local)  / "Programs" / "Opera"    / "opera.exe",
        Path(local)  / "Programs" / "Opera GX" / "opera.exe",
        Path(prog)   / "Opera"    / "opera.exe",
        Path(prog86) / "Opera"    / "opera.exe",
    ]
    for p in candidates:
        if p.exists():
            print(f"[Browser] Opera found at: {p}")
            return str(p)

    try:
        import winreg
        keys = [
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\opera.exe",
            r"SOFTWARE\Clients\StartMenuInternet\OperaStable\shell\open\command",
            r"SOFTWARE\Clients\StartMenuInternet\OperaGXStable\shell\open\command",
            r"SOFTWARE\Clients\StartMenuInternet\opera\shell\open\command",
        ]
        for key_path in keys:
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    k   = winreg.OpenKey(hive, key_path)
                    val = winreg.QueryValue(k, None)
                    winreg.CloseKey(k)
                    exe = val.strip().strip('"').split('"')[0].split(" --")[0].strip()
                    if exe and Path(exe).exists():
                        print(f"[Browser] Opera found via registry: {exe}")
                        return exe
                except Exception:
                    continue
    except Exception:
        pass

    return shutil.which("opera") or None

def _find_exe_windows(prog_name: str) -> Optional[str]:
    try:
        import winreg
        paths_to_try = [
            rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{prog_name}.exe",
            rf"SOFTWARE\Clients\StartMenuInternet\{prog_name}\shell\open\command",
        ]
        for key_path in paths_to_try:
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    k   = winreg.OpenKey(hive, key_path)
                    val = winreg.QueryValue(k, None)
                    winreg.CloseKey(k)
                    exe = val.strip().strip('"').split('"')[0].split(" --")[0].strip()
                    if exe and Path(exe).exists():
                        return exe
                except Exception:
                    continue
    except Exception:
        pass
    return None

_BROWSER_SPECS: dict[str, dict] = {
    "Windows": {
        "chrome":   {"engine": "chromium", "channel": "chrome",  "bins": []},
        "edge":     {"engine": "chromium", "channel": "msedge",  "bins": []},
        "firefox":  {"engine": "firefox",  "channel": None,      "bins": ["firefox.exe"]},
        "opera":    {"engine": "chromium", "channel": None,      "bins": ["opera.exe"],  "special": "opera_windows"},
        "operagx":  {"engine": "chromium", "channel": None,      "bins": [],             "special": "opera_windows"},
        "brave":    {"engine": "chromium", "channel": None,      "bins": ["brave.exe"]},
        "vivaldi":  {"engine": "chromium", "channel": None,      "bins": ["vivaldi.exe"]},
        "safari":   None,
    },
    "Darwin": {
        "chrome":   {"engine": "chromium", "channel": "chrome",  "bins": []},
        "edge":     {"engine": "chromium", "channel": "msedge",  "bins": ["microsoft-edge"]},
        "firefox":  {"engine": "firefox",  "channel": None,      "bins": ["firefox"]},
        "opera":    {"engine": "chromium", "channel": None,      "bins": ["opera"]},
        "operagx":  {"engine": "chromium", "channel": None,      "bins": ["opera"]},
        "brave":    {"engine": "chromium", "channel": None,      "bins": ["brave browser", "brave"]},
        "vivaldi":  {"engine": "chromium", "channel": None,      "bins": ["vivaldi"]},
        "safari":   {"engine": "webkit",   "channel": None,      "bins": []},
    },
    "Linux": {
        "chrome":   {"engine": "chromium", "channel": None,
                     "bins": ["google-chrome", "google-chrome-stable", "chromium-browser", "chromium"]},
        "edge":     {"engine": "chromium", "channel": None,
                     "bins": ["microsoft-edge", "microsoft-edge-stable"]},
        "firefox":  {"engine": "firefox",  "channel": None, "bins": ["firefox"]},
        "opera":    {"engine": "chromium", "channel": None, "bins": ["opera", "opera-stable"]},
        "operagx":  {"engine": "chromium", "channel": None, "bins": ["opera", "opera-stable"]},
        "brave":    {"engine": "chromium", "channel": None, "bins": ["brave-browser", "brave"]},
        "vivaldi":  {"engine": "chromium", "channel": None, "bins": ["vivaldi-stable", "vivaldi"]},
        "safari":   None,
    },
}

_ALIASES: dict[str, str] = {
    "google chrome":   "chrome",
    "google-chrome":   "chrome",
    "microsoft edge":  "edge",
    "ms edge":         "edge",
    "msedge":          "edge",
    "mozilla firefox": "firefox",
    "opera gx":        "operagx",
    "opera_gx":        "operagx",
}


def _resolve_browser(name: str) -> dict | None:
    name   = _ALIASES.get(name.lower().strip(), name.lower().strip())
    os_map = _BROWSER_SPECS.get(_OS, {})
    spec   = os_map.get(name)
    if spec is None:
        return None

    engine  = spec["engine"]
    channel = spec.get("channel")
    bins    = spec.get("bins", [])
    exe     = None

    if spec.get("special") == "opera_windows":
        exe = _find_opera_windows()
        if not exe:
            print(f"[Browser] ⚠️  Opera executable not found on Windows.")
        return {"engine": engine, "exe": exe, "channel": channel}

    for b in bins:
        found = shutil.which(b)
        if found:
            exe = found
            break

    if not exe and _OS == "Darwin":
        app_names = {
            "chrome":  ["Google Chrome.app"],
            "edge":    ["Microsoft Edge.app"],
            "firefox": ["Firefox.app"],
            "opera":   ["Opera.app", "Opera GX.app"],
            "brave":   ["Brave Browser.app"],
            "vivaldi": ["Vivaldi.app"],
        }
        for app in app_names.get(name, []):
            app_dir = Path("/Applications") / app / "Contents" / "MacOS"
            if app_dir.exists():
                found_bins = list(app_dir.iterdir())
                if found_bins:
                    exe = str(found_bins[0])
                    break

    if not exe and _OS == "Windows" and not channel:
        exe = _find_exe_windows(name)

    return {"engine": engine, "exe": exe, "channel": channel}


def _detect_default_browser() -> str:
    try:
        if _OS == "Windows":
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\Shell\Associations"
                r"\UrlAssociations\http\UserChoice",
            )
            prog_id = winreg.QueryValueEx(k, "ProgId")[0].lower()
            winreg.CloseKey(k)
            for kw in ("edge", "firefox", "opera", "brave", "vivaldi", "chrome"):
                if kw in prog_id:
                    return kw
        elif _OS == "Darwin":
            out = subprocess.run(
                ["defaults", "read",
                 "com.apple.LaunchServices/com.apple.launchservices.secure",
                 "LSHandlers"],
                capture_output=True, text=True, timeout=5,
            ).stdout.lower()
            for kw in ("firefox", "opera", "brave", "vivaldi", "safari", "chrome", "edge"):
                if kw in out:
                    return kw
        elif _OS == "Linux":
            out = subprocess.run(
                ["xdg-settings", "get", "default-web-browser"],
                capture_output=True, text=True, timeout=5,
            ).stdout.lower()
            for kw in ("firefox", "opera", "brave", "vivaldi", "chrome", "edge"):
                if kw in out:
                    return kw
    except Exception:
        pass
    return "chrome"


_SEARCH_ENGINES: dict[str, str] = {
    "google":     "https://www.google.com/search?q=",
    "bing":       "https://www.bing.com/search?q=",
    "duckduckgo": "https://duckduckgo.com/?q=",
    "yandex":     "https://yandex.com/search/?text=",
}

_MAC_APP_NAMES: dict[str, str] = {
    "chrome":  "Google Chrome",
    "edge":    "Microsoft Edge",
    "firefox": "Firefox",
    "opera":   "Opera",
    "operagx": "Opera GX",
    "brave":   "Brave Browser",
    "vivaldi": "Vivaldi",
    "safari":  "Safari",
}

# Windows registry lookup names for browsers whose spec has no explicit binary
_WIN_EXE_HINTS: dict[str, str] = {"chrome": "chrome", "edge": "msedge"}


def _open_native(url: str, browser_name: Optional[str]) -> str:
    """
    Opens the user's REAL browser normally — with their own profile,
    logged-in accounts and extensions. No automation attaches, so an
    about:blank tab or a blank profile NEVER shows up.
    If url is empty the browser starts with no URL (its own start page /
    session restore) — exactly as if the user had opened it themselves.
    Works on all three of Windows / macOS / Linux.
    """
    url = _normalize_url(url) if url and url.strip() else ""
    if url == "about:blank":
        url = ""

    name = None
    if browser_name:
        name = _ALIASES.get(browser_name.lower().strip(), browser_name.lower().strip())
    elif not url:
        # No URL → only a window will open; needs the default browser's exe
        name = _detect_default_browser()

    # Specific browser → launch its own executable, exactly like the user would.
    if name:
        if _OS == "Darwin":
            app = _MAC_APP_NAMES.get(name)
            if app:
                cmd = ["open", "-a", app] + ([url] if url else [])
                try:
                    subprocess.run(cmd, check=True, timeout=10)
                    return f"Opened in {name}: {url}" if url else f"Opened {name}."
                except Exception as e:
                    print(f"[Browser] 'open -a {app}' failed ({e}), trying binary…")

        spec = _resolve_browser(name)
        exe  = spec.get("exe") if spec else None
        if not exe and _OS == "Windows":
            if name in ("opera", "operagx"):
                exe = _find_opera_windows()
            else:
                exe = _find_exe_windows(_WIN_EXE_HINTS.get(name, name))
        if exe:
            try:
                subprocess.Popen(
                    [exe, url] if url else [exe],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return f"Opened in {name}: {url}" if url else f"Opened {name}."
            except Exception as e:
                print(f"[Browser] Native launch failed for {name}: {e}")
        print(f"[Browser] '{name}' not found — falling back to default browser.")

    if not url:
        return "Could not find a browser to open."

    # Default browser via the OS — exactly like the user clicking a link.
    try:
        if _OS == "Windows":
            os.startfile(url)                       # ShellExecute → default browser
        elif _OS == "Darwin":
            subprocess.run(["open", url], check=True, timeout=10)
        else:
            subprocess.Popen(
                ["xdg-open", url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        return f"Opened in your default browser: {url}"
    except Exception:
        try:
            if webbrowser.open(url):
                return f"Opened in your default browser: {url}"
        except Exception:
            pass
        return f"Could not open a browser for: {url}"


class _BrowserSession:
    """
    A full session for one browser instance.
    All browsers open on the real profile via launch_persistent_context.
    """

    def __init__(self, browser_name: str):
        self.browser_name = browser_name
        self._spec        = _resolve_browser(browser_name)

        self._loop:    asyncio.AbstractEventLoop | None = None
        self._thread:  threading.Thread | None          = None
        self._ready    = threading.Event()

        self._pw:      Playwright     | None = None
        self._context: BrowserContext | None = None
        self._page:    Page           | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name=f"BrowserThread-{self.browser_name}",
        )
        self._thread.start()
        self._ready.wait(timeout=20)

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._async_init())
        self._ready.set()
        self._loop.run_forever()

    async def _async_init(self):
        self._pw = await async_playwright().start()

    def run(self, coro, timeout: int = 60) -> str:
        if not self._loop:
            raise RuntimeError(f"Session for '{self.browser_name}' not started.")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    def close(self):
        if self._loop:
            asyncio.run_coroutine_threadsafe(self._async_close(), self._loop).result(10)

    async def _async_close(self):
        if self._context:
            try:
                await self._context.close()
            except Exception:
                pass
        if self._pw:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._context = self._page = None

    async def _adopt_page(self) -> Page:
        """
        launch_persistent_context already opens a starting tab.
        Instead of opening a new blank tab (about:blank), it adopts that tab —
        so the user never sees an extra blank tab.
        """
        await asyncio.sleep(0.3)
        pages = self._context.pages
        return pages[0] if pages else await self._context.new_page()

    async def _launch(self):
        """
        Launches the browser with the real user profile.
        Does nothing if the context is already open.
        """
        if self._context is not None:
            return

        if self._spec is None:
            raise RuntimeError(
                f"'{self.browser_name}' bu platformda ({_OS}) desteklenmiyor."
            )

        engine_name = self._spec["engine"]
        exe         = self._spec["exe"]
        channel     = self._spec["channel"]
        engine_obj  = getattr(self._pw, engine_name)

        if engine_name == "firefox":
            profile = _firefox_profile_dir() or str(
                Path.home() / ".jarvis_profiles" / "firefox"
            )
            kwargs: dict = {
                "headless":    False,
                "slow_mo":     0,
                "viewport":    None,
                "no_viewport": True,
                "timeout":     25_000,
            }
            if exe:
                kwargs["executable_path"] = exe
            try:
                self._context = await engine_obj.launch_persistent_context(profile, **kwargs)
            except Exception as e:
                print(f"[Browser] Firefox real profile failed ({e}), using JARVIS profile")
                jarvis = str(Path.home() / ".jarvis_profiles" / "firefox_jarvis")
                Path(jarvis).mkdir(parents=True, exist_ok=True)
                self._context = await engine_obj.launch_persistent_context(jarvis, **kwargs)

            self._page = await self._adopt_page()
            print(f"[Browser] ✅ Firefox launched")
            return

        if engine_name == "webkit":
            safari_profile = str(Path.home() / ".jarvis_profiles" / "safari")
            Path(safari_profile).mkdir(parents=True, exist_ok=True)
            kwargs = {
                "headless":    False,
                "slow_mo":     0,
                "viewport":    None,
                "no_viewport": True,
                "timeout":     25_000,
            }
            self._context = await engine_obj.launch_persistent_context(safari_profile, **kwargs)
            self._page = await self._adopt_page()
            print(f"[Browser] ✅ Safari launched")
            return

        profile = _real_profile_dir(self.browser_name)

        kwargs = {
            "headless":    False,
            "slow_mo":     0,
            "viewport":    None,
            "no_viewport": True,
            "timeout":     25_000,
            "args": [
                "--start-maximized",
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--disable-default-apps",
                "--no-default-browser-check",
            ],
        }

        if exe:
            kwargs["executable_path"] = exe
        elif channel:
            kwargs["channel"] = channel

        label = (
            f"{self.browser_name}"
            + (f"/{channel}" if channel else "")
            + (f" @ {exe}" if exe else "")
        )

        try:
            self._context = await engine_obj.launch_persistent_context(profile, **kwargs)
            self._page = await self._adopt_page()
            print(f"[Browser] ✅ Launched [{label}] profile={profile}")
            return
        except Exception as e:
            print(f"[Browser] ⚠️  Real profile failed for {label}: {e}")

        # The real profile could not be opened (browser already open / locked
        # profile / newer Chrome versions block the real profile under
        # automation). Fall back to a persistent JARVIS automation profile —
        # accounts logged in here once stay logged in on later sessions too.
        jarvis_profile = str(Path.home() / ".jarvis_profiles" / self.browser_name)
        Path(jarvis_profile).mkdir(parents=True, exist_ok=True)
        print(f"[Browser] Retrying with JARVIS profile: {jarvis_profile}")

        try:
            self._context = await engine_obj.launch_persistent_context(jarvis_profile, **kwargs)
            self._page = await self._adopt_page()
            print(f"[Browser] ✅ Launched [{label}] with JARVIS profile "
                  f"(sign-ins persist across sessions)")
        except Exception as e2:
            raise RuntimeError(f"Could not launch {self.browser_name}: {e2}") from e2


    async def _get_page(self) -> Page:
        await self._launch()
        # If somehow page got closed, open a fresh one
        if self._page is None or self._page.is_closed():
            self._page = await self._context.new_page()
            await asyncio.sleep(0.2)
        return self._page

    async def go_to(self, url: str) -> str:

        url      = _normalize_url(url)
        page     = await self._get_page()
        prev_url = page.url

        async def _do_goto(p: Page) -> str:
            """Attempt navigation and return the resulting URL (may still be blank)."""
            try:
                await p.goto(url, wait_until="domcontentloaded", timeout=30_000)
                await asyncio.sleep(0.3)
            except PlaywrightTimeout:
                pass   # page may have partially loaded — check URL below
            except Exception as e:
                print(f"[Browser] goto exception (non-fatal): {e}")
            return p.url

        result_url = await _do_goto(page)

        if result_url in ("about:blank", "", None, prev_url) and prev_url in ("about:blank", "", None):
            print(f"[Browser] Still blank after goto — retrying on new tab: {url}")
            try:
                new_page   = await self._context.new_page()
                self._page = new_page
                result_url = await _do_goto(new_page)
            except Exception as e:
                print(f"[Browser] New-tab retry failed: {e}")

        if result_url and result_url not in ("about:blank", "", None):
            return f"Opened: {result_url}"
        return f"Could not open: {url}"

    async def search(self, query: str, engine: str = "google") -> str:
        base = _SEARCH_ENGINES.get(engine.lower(), _SEARCH_ENGINES["google"])
        return await self.go_to(base + query.replace(" ", "+"))

    async def click(self, selector: str = None, text: str = None) -> str:
        page = await self._get_page()
        try:
            if text:
                await page.get_by_text(text, exact=False).first.click(timeout=8_000)
                return f"Clicked text: '{text}'"
            if selector:
                await page.click(selector, timeout=8_000)
                return f"Clicked selector: {selector}"
            return "No selector or text provided."
        except PlaywrightTimeout:
            return "Element not found (timeout)."
        except Exception as e:
            return f"Click error: {e}"

    async def type_text(self, selector: str = None, text: str = "",
                        clear_first: bool = True) -> str:
        page = await self._get_page()
        try:
            el = page.locator(selector).first if selector else page.locator(":focus")
            if clear_first:
                await el.clear()
            await el.type(text, delay=50)
            return "Text typed."
        except Exception as e:
            return f"Type error: {e}"

    async def scroll(self, direction: str = "down", amount: int = 500) -> str:
        page = await self._get_page()
        try:
            y = amount if direction == "down" else -amount
            await page.mouse.wheel(0, y)
            return f"Scrolled {direction}."
        except Exception as e:
            return f"Scroll error: {e}"

    async def press(self, key: str) -> str:
        page = await self._get_page()
        try:
            await page.keyboard.press(key)
            return f"Pressed: {key}"
        except Exception as e:
            return f"Key error: {e}"

    async def get_text(self) -> str:
        page = await self._get_page()
        try:
            text = await page.inner_text("body")
            return text[:4_000]
        except Exception as e:
            return f"Could not get page text: {e}"

    async def get_url(self) -> str:
        page = await self._get_page()
        return page.url

    async def fill_form(self, fields: dict) -> str:
        page    = await self._get_page()
        results = []
        for selector, value in fields.items():
            try:
                el = page.locator(selector).first
                await el.clear()
                await el.type(str(value), delay=40)
                results.append(f"✓ {selector}")
            except Exception as e:
                results.append(f"✗ {selector}: {e}")
        return "Form filled: " + ", ".join(results)

    async def smart_click(self, description: str) -> str:
        page = await self._get_page()
        for role in ("button", "link", "searchbox", "textbox", "menuitem", "tab"):
            try:
                loc = page.get_by_role(role, name=description)
                if await loc.count() > 0:
                    await loc.first.click(timeout=5_000)
                    return f"Clicked ({role}): '{description}'"
            except Exception:
                pass
        for attempt in (
            lambda: page.get_by_text(description, exact=False).first.click(timeout=5_000),
            lambda: page.get_by_placeholder(description, exact=False).first.click(timeout=5_000),
            lambda: page.locator(
                f'[alt*="{description}" i],[title*="{description}" i],'
                f'[aria-label*="{description}" i]'
            ).first.click(timeout=5_000),
        ):
            try:
                await attempt()
                return f"Clicked: '{description}'"
            except Exception:
                pass
        return f"Could not find element: '{description}'"

    async def smart_type(self, description: str, text: str) -> str:
        page = await self._get_page()
        candidates = [
            ("placeholder", page.get_by_placeholder(description, exact=False)),
            ("label",       page.get_by_label(description, exact=False)),
            ("role",        page.get_by_role("textbox", name=description)),
            ("searchbox",   page.get_by_role("searchbox")),
            ("combobox",    page.get_by_role("combobox", name=description)),
        ]
        for method, loc in candidates:
            try:
                el = loc.first
                if await el.count() == 0:
                    continue
                await el.clear()
                await el.type(text, delay=50)
                return f"Typed into ({method}): '{description}'"
            except Exception:
                continue
        return f"Could not find input: '{description}'"

    async def new_tab(self, url: str = "") -> str:
        page = await self._get_page()
        ctx  = page.context
        new  = await ctx.new_page()
        self._page = new
        if url:
            return await self.go_to(url)
        return "New tab opened."

    async def close_tab(self) -> str:
        page = self._page
        if page and not page.is_closed():
            ctx   = page.context
            await page.close()
            pages = ctx.pages
            self._page = pages[-1] if pages else None
            return "Tab closed."
        return "No active tab to close."

    async def screenshot(self, path: str = None) -> str:
        page = await self._get_page()
        try:
            save_path = path or str(Path.home() / "Desktop" / "jarvis_screenshot.png")
            await page.screenshot(path=save_path, full_page=False)
            return f"Screenshot saved: {save_path}"
        except Exception as e:
            return f"Screenshot error: {e}"

    async def back(self) -> str:
        page = await self._get_page()
        try:
            await page.go_back(timeout=10_000)
            return f"Navigated back: {page.url}"
        except Exception as e:
            return f"Back error: {e}"

    async def forward(self) -> str:
        page = await self._get_page()
        try:
            await page.go_forward(timeout=10_000)
            return f"Navigated forward: {page.url}"
        except Exception as e:
            return f"Forward error: {e}"

    async def reload(self) -> str:
        page = await self._get_page()
        try:
            await page.reload(timeout=15_000)
            return f"Page reloaded: {page.url}"
        except Exception as e:
            return f"Reload error: {e}"

    async def close_browser(self) -> str:
        await self._async_close()
        return f"{self.browser_name} closed."

class _SessionRegistry:
    """Manages all active browser sessions."""

    def __init__(self):
        self._sessions:        dict[str, _BrowserSession] = {}
        self._active_browser:  str                        = ""
        self._lock             = threading.Lock()
        self._last_native_url: str                        = ""

    def has(self, browser_name: str | None = None) -> bool:
        """Is there an active automation session for this browser (or any)?"""
        with self._lock:
            if not browser_name:
                return bool(self._sessions)
            name = _ALIASES.get(browser_name.lower().strip(), browser_name.lower().strip())
            return name in self._sessions

    def note_native_url(self, url: str) -> None:
        self._last_native_url = url

    def pop_native_url(self) -> str:
        """Returns the last natively-opened URL once (consumed to avoid repeats)."""
        url, self._last_native_url = self._last_native_url, ""
        return url

    def _get_or_create(self, browser_name: str) -> _BrowserSession:
        with self._lock:
            if browser_name not in self._sessions:
                sess = _BrowserSession(browser_name)
                sess.start()
                self._sessions[browser_name] = sess
                print(f"[Registry] New session: {browser_name}")
            return self._sessions[browser_name]

    def get(self, browser_name: str | None = None) -> _BrowserSession:
        if not browser_name:
            browser_name = self._active_browser or _detect_default_browser()
        browser_name = _ALIASES.get(browser_name.lower().strip(), browser_name.lower().strip())
        sess = self._get_or_create(browser_name)
        self._active_browser = browser_name
        return sess

    def switch(self, browser_name: str) -> str:
        browser_name = _ALIASES.get(browser_name.lower().strip(), browser_name.lower().strip())
        self._get_or_create(browser_name)
        self._active_browser = browser_name
        return f"Active browser → {browser_name}"

    def close_one(self, browser_name: str) -> str:
        with self._lock:
            sess = self._sessions.pop(browser_name, None)
        if sess:
            sess.close()
            if self._active_browser == browser_name:
                self._active_browser = ""
            return f"{browser_name} closed."
        return f"No active session for: {browser_name}"

    def close_all(self) -> str:
        with self._lock:
            names    = list(self._sessions.keys())
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._active_browser = ""
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass
        return "All browsers closed: " + (", ".join(names) if names else "none")

    def list_sessions(self) -> str:
        with self._lock:
            if not self._sessions:
                return "No active browser sessions."
            lines = []
            for name in self._sessions:
                marker = " ◀ active" if name == self._active_browser else ""
                lines.append(f"  • {name}{marker}")
            return "Open browsers:\n" + "\n".join(lines)


_registry = _SessionRegistry()

# ── Native Windows Chrome Context & Phase 8 + 10.4 Smart-Wait Input Helpers ──
_CHROME_CTX: dict = {
    "active_site": "",   # "chatgpt" | "google" | "chrome_address_bar" | ""
    "hwnd": 0,
    "url": "",
    "last_text": "",
    "ts": 0.0,
}


def _is_navigated_url(text: str) -> bool:
    """Return True if `text` is a browser URL (NOT an editable plain-text search draft)."""
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if low.startswith(("http://", "https://", "chrome://", "edge://", "about:", "file://", "view-source:", "devtools://")):
        return True
    # Bare domain without spaces (e.g. "google.com", "www.youtube.com/watch?v=...")
    if " " not in t and re.match(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/.*)?$", low):
        return True
    return False


def _read_chrome_omnibox_text(hwnd: int) -> str:
    """Read the live text currently inside Chrome's address/search bar without modifying it."""
    if _OS != "Windows" or not hwnd:
        return str(_CHROME_CTX.get("last_text") or "")
    from core.app_registry import _force_foreground, _send_hotkey_vk
    import win32con
    try:
        import pyperclip
        _force_foreground(hwnd)
        time.sleep(0.06)
        prev_clip = pyperclip.paste()
        sentinel = "__ULTRON_OMNIBOX_READ__"
        pyperclip.copy(sentinel)
        time.sleep(0.03)
        # Ctrl+L selects the full omnibox text without altering it; Ctrl+C copies it.
        _send_hotkey_vk([win32con.VK_CONTROL], ord("L"))
        time.sleep(0.08)
        _send_hotkey_vk([win32con.VK_CONTROL], ord("C"))
        time.sleep(0.08)
        got = pyperclip.paste()
        # Restore user's clipboard cleanly
        if isinstance(prev_clip, str):
            pyperclip.copy(prev_clip)
        if got and got != sentinel:
            return got.strip()
    except Exception:
        pass
    return ""


def get_chrome_context() -> dict:
    return dict(_CHROME_CTX)


def _probe_chrome_omnibox(hwnd: int) -> tuple[str, str]:
    """Check whether Chrome's real address/search bar is ready without artificial delay."""
    if _OS != "Windows" or not hwnd:
        return "loading", "no Chrome window"
    try:
        import pywinauto
        app = pywinauto.Application(backend="uia").connect(handle=hwnd)
        win = app.window(handle=hwnd)
        for ed in win.descendants(control_type="Edit"):
            try:
                nm = (ed.window_text() or "").lower()
                if any(k in nm for k in ("address", "search", "omnibox", "url")):
                    return "ready", "uia_omnibox_ready"
            except Exception:
                continue
    except Exception:
        pass
    try:
        import win32gui
        if win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd) and (win32gui.GetWindowText(hwnd) or "").strip():
            return "ready", "window_visible_ready"
    except Exception:
        pass
    return "loading", "waiting for Chrome UI"


def _ensure_chrome_ready(timeout_s: float = 14.0) -> tuple[int, str]:
    """Open Chrome if needed and wait adaptively until responsive & ready (0 delay if already ready!)."""
    if _OS != "Windows":
        return 0, "Native Chrome focus is Windows-only."
    from core.app_registry import wait_for_app_ready
    res = wait_for_app_ready(
        "chrome",
        ui_probe=_probe_chrome_omnibox,
        launch_if_needed=True,
        timeout_s=timeout_s,
    )
    if not res.ready:
        return 0, res.reason
    return res.hwnd, res.title or "Google Chrome"


def _focus_chrome_address_bar(hwnd: int, *, select_all: bool = False) -> tuple[bool, str]:
    """Focus Chrome's real Address & Search bar via UIA first, then guaranteed foreground Ctrl+L.
    Does NOT blindly press Ctrl+A unless `select_all=True` so callers never wipe existing draft text."""
    if _OS != "Windows" or not hwnd:
        return False, "No Chrome window handle."
    from core.app_registry import _force_foreground, _send_hotkey_vk
    import ctypes
    import win32con
    import win32gui

    # Ensure Windows allows foreground handoff from ULTRON's PyQt window to Chrome
    if not _force_foreground(hwnd):
        try:
            # Brief Alt press unlocks SetForegroundWindow on Windows 11
            ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0x12, 0, 0x0002, 0)
            time.sleep(0.04)
            _force_foreground(hwnd)
        except Exception:
            pass

    try:
        import pywinauto
        app = pywinauto.Application(backend="uia").connect(handle=hwnd)
        win = app.window(handle=hwnd)
        for ed in win.descendants(control_type="Edit"):
            try:
                nm = (ed.window_text() or "").lower()
                if any(k in nm for k in ("address", "search", "omnibox", "url")):
                    ed.click_input()
                    time.sleep(0.06)
                    if select_all:
                        _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                        time.sleep(0.04)
                    return True, "uia_omnibox"
            except Exception:
                continue
    except Exception:
        pass

    try:
        _force_foreground(hwnd)
        time.sleep(0.08)
        _send_hotkey_vk([win32con.VK_CONTROL], ord("L"))
        time.sleep(0.10)
        if select_all:
            _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
            time.sleep(0.04)
        if win32gui.GetForegroundWindow() == hwnd:
            return True, "foreground_ctrl_l"
        # Even if focus check lags by a frame, Chrome received foreground + Ctrl+L
        return True, "ctrl_l_sent"
    except Exception as e:
        return False, f"Could not focus Chrome address bar: {e}"


def _sync_chrome_draft(text: str, hwnd: int, active_site: str = "chrome_address_bar") -> None:
    """Keep `_CHROME_CTX` and `ChromeBrowserAgent._last_address_text` in sync across all Chrome tools."""
    _CHROME_CTX.update({
        "active_site": active_site,
        "hwnd": int(hwnd or 0),
        "last_text": text,
        "ts": time.time(),
    })
    try:
        from core.chrome_browser_agent import get_chrome_browser_agent
        get_chrome_browser_agent()._last_address_text = text
    except Exception:
        pass


def _native_chrome_search_or_type(
    text: str,
    submit: bool = True,
    engine: str = "google",
    new_tab_if_busy: bool = True,
    clear_first: bool = False,
    mode: str = "auto",   # "auto" | "append" | "replace" | "clear" | "submit_only"
) -> str:
    """Reliable Windows Chrome opening, NON-DESTRUCTIVE address/search typing, appending, and submission.
    STRICT DEFAULT RULE:
      - NEVER erases existing non-URL draft text unless `clear_first=True` or `mode='clear'`/`'replace'`!
      - Empty `text` with `submit=True` (e.g. 'search pannu') presses Enter on the EXISTING bar text!
      - Continuing phrases (e.g. 'and what is python') ALWAYS append cleanly with smart spacing!
    """
    from urllib.parse import quote_plus
    from core.app_registry import _force_foreground, _send_hotkey_vk, open_website_in_chrome
    from core.text_editing_agent import TextEditOp, apply_text_edit
    from actions._whatsapp_driver import enter_unicode_text
    import win32con
    import win32gui

    clean = (text or "").strip()
    hwnd, cur_title = _ensure_chrome_ready()
    if not hwnd:
        return f"Could not open or focus Google Chrome: {cur_title}"

    # Explicit clear ONLY when requested (e.g. "delete previous text" / "erase previous msg")
    if mode == "clear":
        ok_focus, _ = _focus_chrome_address_bar(hwnd, select_all=True)
        if not ok_focus:
            return "Opened Chrome, but could not focus the search bar to clear it."
        _send_hotkey_vk([], win32con.VK_BACK)
        time.sleep(0.06)
        _sync_chrome_draft("", hwnd, "chrome_address_bar")
        return "Cleared the Chrome search bar."

    in_dictation_ctx = (
        _CHROME_CTX.get("active_site") == "chrome_address_bar"
        and (time.time() - float(_CHROME_CTX.get("ts", 0.0))) < 300.0
    )

    # Read existing omnibox text WITHOUT modifying it so we NEVER accidentally lose prior words!
    def _current_draft() -> str:
        live = _read_chrome_omnibox_text(hwnd)
        if live and not _is_navigated_url(live):
            return live
        if live and _is_navigated_url(live):
            return ""
        # Fallback to recently typed draft if clipboard readback missed on a fresh omnibox
        if in_dictation_ctx and _CHROME_CTX.get("last_text") and not _is_navigated_url(str(_CHROME_CTX["last_text"])):
            return str(_CHROME_CTX["last_text"]).strip()
        return ""

    # Pure submit of whatever is already typed in Chrome's search bar ("search pannu", "press enter")!
    if mode == "submit_only" or (submit and not clean):
        draft = _current_draft()
        _force_foreground(hwnd)
        time.sleep(0.06)
        # Focus omnibox (Ctrl+L) and press Enter directly — NEVER overwrites existing text!
        _send_hotkey_vk([win32con.VK_CONTROL], ord("L"))
        time.sleep(0.08)
        _send_hotkey_vk([], win32con.VK_RETURN)
        time.sleep(0.45)
        new_title = (win32gui.GetWindowText(hwnd) or cur_title or "Google Chrome").strip()
        _sync_chrome_draft("", hwnd, "google")
        return f"Searched '{draft or 'current Chrome query'}' in Google Chrome (tab: '{new_title}')."

    # Focus-only ("Open Chrome and type what I am saying") — keep any existing draft untouched!
    if not submit and not clean:
        ok_focus, focus_method = _focus_chrome_address_bar(hwnd, select_all=False)
        if not ok_focus:
            return f"Opened Chrome, but could not focus the address/search bar ({focus_method})."
        draft = _current_draft()
        _send_hotkey_vk([], win32con.VK_END)
        _sync_chrome_draft(draft, hwnd, "chrome_address_bar")
        if draft:
            return f"Chrome search bar is ready with your existing text '{draft}'. Tell me what to add or say 'search' to submit."
        return "Opened Chrome and focused the search bar. I'm ready — tell me what to type."

    # Non-destructive typing & appending (DEFAULT whenever NOT explicitly cleared!)
    if not submit or mode == "append" or (
        in_dictation_ctx
        and not clear_first
        and re.match(r"^(?:and|plus|also|or|with|about|vs\.?|versus)\b", clean, re.I)
    ):
        existing = "" if (clear_first or mode == "replace") else _current_draft()
        if existing:
            ed = apply_text_edit(existing, TextEditOp.APPEND, text=clean, prevent_duplicate=True)
            if ed.duplicate_prevented:
                _sync_chrome_draft(existing, hwnd, "chrome_address_bar")
                if submit:
                    _send_hotkey_vk([win32con.VK_CONTROL], ord("L"))
                    time.sleep(0.06)
                    _send_hotkey_vk([], win32con.VK_RETURN)
                    time.sleep(0.45)
                    new_title = (win32gui.GetWindowText(hwnd) or cur_title or "Google Chrome").strip()
                    _sync_chrome_draft("", hwnd, "google")
                    return f"Searched '{existing}' in Google Chrome (tab: '{new_title}')."
                return f"'{clean}' is already at the end of Chrome's search bar ('{existing}'). Skipped duplicate text."
            final_text = ed.after
        else:
            final_text = clean

        ok_focus, focus_method = _focus_chrome_address_bar(hwnd, select_all=True)
        if not ok_focus:
            return f"Opened Chrome, but could not focus the address/search bar ({focus_method})."
        ok_type, type_method = enter_unicode_text(final_text, method="clipboard_ctrl_v")
        if not ok_type:
            return f"Focused Chrome's search bar, but failed to type '{final_text}'."
        time.sleep(0.06)
        # Drop any inline omnibox autocomplete suffix without touching user text
        _send_hotkey_vk([], win32con.VK_DELETE)
        time.sleep(0.05)
        _send_hotkey_vk([], win32con.VK_END)
        # Verify both previous & new text remain in omnibox when appending
        verified_txt = _read_chrome_omnibox_text(hwnd)
        if verified_txt and not _is_navigated_url(verified_txt):
            obs = verified_txt
        else:
            obs = final_text
        _send_hotkey_vk([], win32con.VK_END)
        _sync_chrome_draft(obs, hwnd, "chrome_address_bar")

        if submit:
            _send_hotkey_vk([], win32con.VK_RETURN)
            time.sleep(0.45)
            new_title = (win32gui.GetWindowText(hwnd) or cur_title or "Google Chrome").strip()
            _sync_chrome_draft("", hwnd, "google")
            return f"Typed and searched '{obs}' in Google Chrome (tab: '{new_title}')."

        if existing:
            return f"Continued writing in Chrome — now shows '{obs}' without erasing '{existing}' (input={type_method})."
        return f"Typed '{obs}' into Chrome's search bar without submitting (focus={focus_method}, input={type_method})."

    # Full search (new query with submit=True)
    # If the user already typed a draft in dictation ctx and explicitly asks to search something that already matches:
    existing_draft = _current_draft()
    if in_dictation_ctx and existing_draft and not clear_first:
        if clean.lower() == existing_draft.lower():
            _force_foreground(hwnd)
            _send_hotkey_vk([win32con.VK_CONTROL], ord("L"))
            time.sleep(0.06)
            _send_hotkey_vk([], win32con.VK_RETURN)
            time.sleep(0.45)
            new_title = (win32gui.GetWindowText(hwnd) or cur_title or "Google Chrome").strip()
            _sync_chrome_draft("", hwnd, "google")
            return f"Searched '{existing_draft}' in Google Chrome (tab: '{new_title}')."

    # Open a new tab if Chrome is currently showing an unrelated site (so we don't overwrite it),
    # or reuse the active tab when already on New Tab / Google / freshly focused dictation bar!
    low_t = (cur_title or "").lower()
    use_new_tab = (
        new_tab_if_busy
        and not in_dictation_ctx
        and bool(low_t)
        and ("new tab" not in low_t)
        and ("google" not in low_t or "google chrome" == low_t)
    )

    _force_foreground(hwnd)
    time.sleep(0.08)
    if use_new_tab:
        _send_hotkey_vk([win32con.VK_CONTROL], ord("T"))
        time.sleep(0.22)
        focus_method = "ctrl_t_new_tab"
        ok_focus = True
    else:
        ok_focus, focus_method = _focus_chrome_address_bar(hwnd, select_all=True)

    base = _SEARCH_ENGINES.get((engine or "google").lower(), _SEARCH_ENGINES["google"])
    search_url = base + quote_plus(clean)

    # Type cleanly into Chrome's real search/address bar and press Enter so the user
    # sees their exact query typed and searched directly in Chrome!
    if ok_focus:
        if (engine or "google").lower() == "google":
            ok_type, type_method = enter_unicode_text(clean, method="clipboard_ctrl_v")
        else:
            ok_type, type_method = enter_unicode_text(search_url, method="clipboard_ctrl_v")
        if ok_type:
            time.sleep(0.08)
            _send_hotkey_vk([], win32con.VK_RETURN)
            time.sleep(0.45)
            new_title = (win32gui.GetWindowText(hwnd) or cur_title or "Google Chrome").strip()
            _sync_chrome_draft("", hwnd, "google")
            _CHROME_CTX["url"] = search_url
            _registry.note_native_url(search_url)
            return f"Typed and searched '{clean}' in Google Chrome (tab: '{new_title}', focus={focus_method}, input={type_method})."

    # Fallback: open Google search URL directly in Chrome
    ok_url, msg = open_website_in_chrome(
        search_url,
        title_patterns=(clean.lower()[:18], "google search", "google"),
        display_name=f"Google Search: {clean}",
    )
    _sync_chrome_draft("", hwnd, "google")
    _CHROME_CTX["url"] = search_url
    if ok_url:
        _registry.note_native_url(search_url)
        return f"Searched '{clean}' in Google Chrome — {msg}"
    return f"Could not complete Chrome search for '{clean}': {msg}"


def _switch_to_chrome_tab(patterns: tuple[str, ...]) -> tuple[int, str]:
    """Focus an already-open Chrome tab whose title matches any pattern."""
    if _OS != "Windows":
        return 0, ""
    from core.app_registry import _SPECS_BY_KEY, _force_foreground, _get_chrome_tabs_uia, find_app_windows
    wins = find_app_windows(_SPECS_BY_KEY["chrome"], include_invisible=False)
    pats = tuple(p.lower() for p in patterns)
    for w in wins:
        if any(p in (w.title or "").lower() for p in pats):
            _force_foreground(w.hwnd)
            return w.hwnd, w.title
        for tab in _get_chrome_tabs_uia(w.hwnd):
            if any(p in tab["title"].lower() for p in pats):
                try:
                    _force_foreground(w.hwnd)
                    tab["item"].select()
                    time.sleep(0.18)
                    return w.hwnd, tab["title"]
                except Exception:
                    pass
    return 0, ""


def _find_chatgpt_composer_uia(hwnd: int):
    """Find ChatGPT's real prompt input element inside Chrome via UIA (returns (el, score) or (None, -1))."""
    if _OS != "Windows" or not hwnd:
        return None, -1
    import win32gui
    try:
        import pywinauto
        app = pywinauto.Application(backend="uia").connect(handle=hwnd)
        win = app.window(handle=hwnd)
        wrect = win32gui.GetWindowRect(hwnd)
        wy_top, wy_bot = wrect[1], wrect[3]
        content_top = wy_top + 120

        best_el = None
        best_score = -1
        for ctype in ("Edit", "Document"):
            try:
                nodes = win.descendants(control_type=ctype)
            except Exception:
                nodes = []
            for nd in nodes:
                try:
                    nm = (nd.window_text() or "").strip().lower()
                    if any(bad in nm for bad in ("address", "omnibox", "search tabs", "find in page")):
                        continue
                    r = nd.rectangle()
                    if r.top < content_top or (r.right - r.left) < 120 or (r.bottom - r.top) < 16:
                        continue
                    score = 10
                    if any(good in nm for good in ("ask anything", "message chatgpt", "prompt", "message", "ask", "chat")):
                        score += 50
                    if ctype == "Edit":
                        score += 20
                    if r.top >= wy_top + int((wy_bot - wy_top) * 0.35):
                        score += 15
                    if score > best_score:
                        best_score = score
                        best_el = nd
                except Exception:
                    continue
        return best_el, best_score
    except Exception:
        return None, -1


def _wait_chatgpt_composer_ready(hwnd: int, timeout_s: float = 12.0) -> tuple[bool, str]:
    """Adaptive Phase 10.4 wait until ChatGPT's prompt composer is actually mounted & focused (0 delay if ready!)."""
    from core.app_registry import _force_foreground
    _force_foreground(hwnd)
    deadline = time.perf_counter() + max(2.0, float(timeout_s))
    poll = 0.15
    while time.perf_counter() < deadline:
        el, score = _find_chatgpt_composer_uia(hwnd)
        if el is not None:
            try:
                el.click_input()
                time.sleep(0.10)
                return True, f"uia_chatgpt_composer(score={score})"
            except Exception:
                pass
        time.sleep(poll)
        poll = min(0.45, poll * 1.2)
    return False, f"ChatGPT prompt input did not become ready within {timeout_s:.0f}s (page may still be loading or require sign-in)."


def _native_chrome_open_chatgpt() -> str:
    """Open ChatGPT in Chrome, wait adaptively until page & composer are ready, and record context."""
    from core.app_registry import open_website_in_chrome
    existing_hwnd, existing_title = _switch_to_chrome_tab(("chatgpt",))
    if existing_hwnd:
        _CHROME_CTX.update({"active_site": "chatgpt", "hwnd": existing_hwnd, "url": "https://chatgpt.com/", "ts": time.time()})
        return f"Focused existing ChatGPT tab in Chrome ('{existing_title}'). Ready for your prompt."

    ok, detail = open_website_in_chrome("https://chatgpt.com/", ("chatgpt", "openai"), "ChatGPT")
    hwnd, _title = _switch_to_chrome_tab(("chatgpt", "openai"))
    if not hwnd:
        hwnd, _title = _ensure_chrome_ready(timeout_s=8.0)
    if ok and hwnd:
        _registry.note_native_url("https://chatgpt.com/")
        _CHROME_CTX.update({"active_site": "chatgpt", "hwnd": hwnd, "url": "https://chatgpt.com/", "ts": time.time()})
        ready_ok, ready_info = _wait_chatgpt_composer_ready(hwnd, timeout_s=8.0)
        if ready_ok:
            return f"Opened ChatGPT in Chrome and verified prompt box ready ({detail})."
        return f"Opened ChatGPT in Chrome ({detail}; {ready_info})."
    return f"Could not open ChatGPT in Chrome: {detail}"


def _native_chrome_chatgpt_type(text: str, submit: bool = False) -> str:
    """Type exact text into ChatGPT's prompt box in Chrome; submit ONLY when explicitly requested."""
    from core.app_registry import _send_hotkey_vk
    from actions._whatsapp_driver import enter_unicode_text
    import win32con

    clean = (text or "").strip()
    if not clean:
        return _native_chrome_open_chatgpt()

    hwnd, title = _switch_to_chrome_tab(("chatgpt",))
    if not hwnd:
        open_msg = _native_chrome_open_chatgpt()
        hwnd, title = _switch_to_chrome_tab(("chatgpt", "openai"))
        if not hwnd:
            return f"Could not focus ChatGPT in Chrome: {open_msg}"

    ok_focus, focus_info = _wait_chatgpt_composer_ready(hwnd, timeout_s=12.0)
    if not ok_focus:
        return (
            f"ChatGPT tab ('{title}') is open in Chrome, but I could not verify focus on its prompt input box "
            f"({focus_info})."
        )

    ok_type, type_method = enter_unicode_text(clean)
    if not ok_type:
        return f"Focused ChatGPT prompt box, but failed to enter text '{clean}'."

    _CHROME_CTX.update({"active_site": "chatgpt", "hwnd": hwnd, "url": "https://chatgpt.com/", "ts": time.time()})

    if submit:
        time.sleep(0.10)
        _send_hotkey_vk([], win32con.VK_RETURN)
        return f"Entered and submitted '{clean}' in ChatGPT (Chrome tab: '{title}', focus={focus_info}, input={type_method})."

    return f"Typed '{clean}' into ChatGPT's prompt box without submitting (Chrome tab: '{title}', focus={focus_info}, input={type_method})."


def browser_control(
    parameters:    dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params  = dict(parameters or {})
    action  = str(params.get("action") or "").lower().strip()
    browser = str(params.get("browser") or "").lower().strip() or None
    result  = "Unknown action."

    # ── Smart action inference when LLM omits `action` (prevents Playwright hijack!) ──
    if not action:
        raw_q = str(params.get("query") or "").strip()
        raw_u = str(params.get("url") or "").strip()
        raw_t = str(params.get("text") or "").strip()
        if raw_u:
            action = "go_to"
        elif raw_q:
            low_q = raw_q.lower()
            try:
                from core.app_registry import OFFICIAL_WEBSITES
                _known_sites = set(OFFICIAL_WEBSITES.keys())
            except Exception:
                _known_sites = set()
            _known_sites.update({
                "youtube", "instagram", "whatsapp web", "chatgpt", "gmail",
                "github", "google", "facebook", "linkedin", "reddit",
                "netflix", "amazon", "flipkart", "twitter", "x", "canva", "claude", "gemini",
            })
            if low_q in _known_sites or re.match(r"^(?:https?://|www\.|[a-z0-9-]+\.(?:com|org|net|in|io|ai|dev)\b)", low_q):
                action = "go_to"
                params["url"] = raw_q
            else:
                action = "search"
        elif raw_t:
            action = "type_only"

    # ── Phase 8 + Section 4/5 Context-Sensitive Search Composition & Real Chrome Native Handlers ──
    # ALWAYS run natively on the user's REAL Chrome window on Windows.
    # When active tab is YouTube (and user didn't request Chrome address bar), type_only/append/submit/clear_bar
    # automatically use YouTube's in-page search bar via SearchCompositionManager!
    _is_chrome_target = (not browser) or ("chrome" in browser)
    if _OS == "Windows" and _is_chrome_target:
        _explicit_search_target = str(params.get("search_target") or "").strip().lower()
        # Context-aware helper: when active Chrome tab is an AI composer or web app (ChatGPT, Claude,
        # Instagram, Gmail, WhatsApp Web) and the user did NOT explicitly ask for Chrome's address bar,
        # ALWAYS route type_only / append / replace_text / submit / clear_bar to that website's actual field!
        def _active_inpage_app() -> tuple[int, str]:
            if _explicit_search_target in ("chrome", "omnibox", "chrome_omnibox", "address_bar", "address bar", "google"):
                return 0, ""
            try:
                from core.chrome_browser_agent import get_chrome_browser_agent
                c_ctx = get_chrome_browser_agent().get_active_page_context()
                if c_ctx.get("ok"):
                    sk = str(c_ctx.get("site") or "").lower()
                    if sk in ("chatgpt", "claude", "instagram", "gmail", "whatsapp"):
                        return int(c_ctx.get("hwnd") or 0), sk
            except Exception:
                pass
            return 0, ""

        def _focus_inpage_composer(app_hwnd: int, app_site: str) -> tuple[bool, str, Any, Any]:
            from core.universal_text_engine import get_universal_text_engine, get_adapter
            eng_u = get_universal_text_engine()
            u_ctx = eng_u.detect_context(target_hwnd=app_hwnd)
            role_want = "search" if app_site == "instagram" and action in ("focus_search", "focus_search_bar", "click_search_bar") else "composer"
            fld, _ = get_adapter(u_ctx.app_key).match_field(u_ctx.visible_fields, role_want)
            if fld is None:
                fld, _ = get_adapter(u_ctx.app_key).match_field(u_ctx.visible_fields, "auto")
            if fld is None:
                return False, f"Could not find {app_site} input field in active tab ('{u_ctx.window_title}').", u_ctx, None
            ok_f, f_info = eng_u._focus_field(u_ctx, fld)
            return ok_f, f_info, u_ctx, fld

        if action in ("focus_search", "focus_search_bar", "click_search_bar", "search_ready", "prepare_search", "open_and_focus_search"):
            _ip_hwnd, _ip_site = _active_inpage_app()
            if _ip_hwnd and _ip_site in ("chatgpt", "claude", "instagram", "gmail", "whatsapp") and action != "open_and_focus_search":
                ok_f, f_info, u_ctx, fld = _focus_inpage_composer(_ip_hwnd, _ip_site)
                res = (
                    f"{_ip_site.title()} input box ('{fld.name}') is focused and ready. Tell me what to type."
                    if ok_f and fld is not None
                    else f"Failed: {f_info}"
                )
                _log(player, res)
                return res
            from core.search_composition import get_search_composition_manager
            t_app = str(params.get("target_app") or ("chrome" if "chrome" in (browser or "") else "auto")).strip().lower()
            exp_t = _explicit_search_target or ("youtube" if action == "open_and_focus_search" else "")
            r = get_search_composition_manager().focus_search_bar(
                explicit_target=exp_t,
                open_youtube=(action == "open_and_focus_search" or bool(params.get("open_youtube", False))),
                target_app=t_app,
                clear_first=bool(params.get("clear_first", False)),
            )
            res = r.get("message") or r.get("error") or str(r)
            _log(player, res)
            return res

        if action in ("minimize_chrome", "restore_chrome", "switch_window", "switch_chrome_window", "close_chrome_window"):
            from core.chrome_browser_agent import get_chrome_browser_agent
            cba = get_chrome_browser_agent()
            if action == "minimize_chrome":
                r = cba.minimize_chrome()
            elif action == "restore_chrome":
                r = cba.restore_chrome()
            elif action in ("switch_window", "switch_chrome_window"):
                r = cba.switch_chrome_window(target=str(params.get("target") or params.get("query") or ""))
            else:
                r = cba.close_active_window()
            res = r.get("message") or r.get("error") or str(r)
            _log(player, res)
            return res

        if action in ("type_only", "chrome_type"):
            txt_in = str(params.get("text") or params.get("query") or "")
            _ip_hwnd, _ip_site = _active_inpage_app()
            if _ip_hwnd and _ip_site in ("chatgpt", "claude", "instagram", "gmail", "whatsapp"):
                if not txt_in.strip():
                    ok_f, f_info, _, fld = _focus_inpage_composer(_ip_hwnd, _ip_site)
                    res = (
                        f"{_ip_site.title()} input box ('{fld.name}') is ready. Tell me what to type."
                        if ok_f and fld is not None
                        else f"Failed: {f_info}"
                    )
                else:
                    from core.universal_text_engine import get_universal_text_engine
                    r_u = get_universal_text_engine().enter_text(
                        txt_in,
                        field_role="composer",
                        submit=False,
                        clear_first=bool(params.get("clear_first", False)),
                        target_hwnd=_ip_hwnd,
                    )
                    res = str(r_u.get("message") or r_u.get("error") or r_u)
                    if not r_u.get("ok") and not res.lower().startswith("failed"):
                        res = f"Failed: {res}"
                    if r_u.get("ok"):
                        _sync_chrome_draft(txt_in, _ip_hwnd, _ip_site)
                _log(player, res)
                return res
            from core.search_composition import get_search_composition_manager
            r = get_search_composition_manager().compose_type(
                txt_in,
                explicit_target=_explicit_search_target,
                clear_first=bool(params.get("clear_first", False)),
            )
            res = r.get("message") or r.get("error") or str(r)
            if isinstance(r, dict) and not r.get("ok") and not res.lower().startswith("failed"):
                res = f"Failed: {res}"
            if r.get("ok") and r.get("accumulated_text") is not None:
                _sync_chrome_draft(str(r["accumulated_text"]), int(r.get("hwnd") or 0), str(r.get("target_kind") or "chrome_address_bar"))
            _log(player, res)
            return res

        if action in ("append", "chrome_append", "continue_typing", "continue_writing"):
            txt_in = str(params.get("text") or params.get("query") or "")
            _ip_hwnd, _ip_site = _active_inpage_app()
            if _ip_hwnd and _ip_site in ("chatgpt", "claude", "instagram", "gmail", "whatsapp"):
                ok_f, f_info, u_ctx, fld = _focus_inpage_composer(_ip_hwnd, _ip_site)
                if not ok_f or fld is None:
                    res = f"Failed: {f_info}"
                elif not txt_in.strip():
                    res = f"{_ip_site.title()} input box ('{fld.name}') is ready. Tell me what to type."
                else:
                    from core.app_registry import _send_hotkey_vk
                    from core.universal_text_engine import _read_uia_element_text
                    from actions._whatsapp_driver import enter_unicode_text
                    import win32con
                    before_c = fld.value_preview if fld.source == "cdp_dom" else (_read_uia_element_text(fld.uia_el) if fld.uia_el is not None else "")
                    _send_hotkey_vk([win32con.VK_CONTROL], win32con.VK_END)
                    time.sleep(0.05)
                    add_clean = txt_in.strip()
                    sep = "" if (not before_c or before_c.endswith((" ", "\n")) or add_clean.startswith((" ", ".", ",", "!", "?"))) else " "
                    ok_t, in_m = enter_unicode_text(sep + add_clean, method="clipboard_ctrl_v")
                    if bool(params.get("submit", False)) and ok_t:
                        time.sleep(0.08)
                        _send_hotkey_vk([], win32con.VK_RETURN)
                    time.sleep(0.08)
                    after_c = _read_uia_element_text(fld.uia_el) if fld.uia_el is not None else ""
                    if ok_t:
                        _sync_chrome_draft(after_c or (before_c + sep + add_clean), _ip_hwnd, _ip_site)
                        res = f"Typed in {_ip_site.title()}'s input box ('{fld.name}'): '{after_c or (before_c + sep + add_clean)}' (input={in_m})."
                    else:
                        res = f"Failed: Could not type into {_ip_site.title()}'s input box ({in_m})."
                _log(player, res)
                return res
            from core.search_composition import get_search_composition_manager
            r = get_search_composition_manager().compose_append(
                txt_in,
                explicit_target=_explicit_search_target,
                submit=bool(params.get("submit", False)),
            )
            res = r.get("message") or r.get("error") or str(r)
            if isinstance(r, dict) and not r.get("ok") and not res.lower().startswith("failed"):
                res = f"Failed: {res}"
            if r.get("ok") and r.get("accumulated_text") is not None:
                _sync_chrome_draft(str(r["accumulated_text"]), int(r.get("hwnd") or 0), str(r.get("target_kind") or "chrome_address_bar"))
            _log(player, res)
            return res

        if action in ("submit", "chrome_submit", "submit_search"):
            _ip_hwnd, _ip_site = _active_inpage_app()
            if _ip_hwnd and _ip_site in ("chatgpt", "claude"):
                ok_f, f_info, _, fld = _focus_inpage_composer(_ip_hwnd, _ip_site)
                if ok_f and fld is not None:
                    from core.app_registry import _send_hotkey_vk
                    import win32con
                    _send_hotkey_vk([], win32con.VK_RETURN)
                    res = f"Submitted current prompt in {_ip_site.title()}."
                else:
                    res = f"Failed: {f_info}"
                _log(player, res)
                return res
            from core.search_composition import get_search_composition_manager
            r = get_search_composition_manager().compose_submit(explicit_target=_explicit_search_target)
            res = r.get("message") or r.get("error") or str(r)
            if isinstance(r, dict) and not r.get("ok") and not res.lower().startswith("failed"):
                res = f"Failed: {res}"
            _log(player, res)
            return res

        if action in ("clear_bar", "chrome_clear", "clear_search"):
            _ip_hwnd, _ip_site = _active_inpage_app()
            if _ip_hwnd and _ip_site in ("chatgpt", "claude"):
                ok_f, f_info, _, fld = _focus_inpage_composer(_ip_hwnd, _ip_site)
                if ok_f and fld is not None:
                    from core.app_registry import _send_hotkey_vk
                    import win32con
                    _send_hotkey_vk([win32con.VK_CONTROL], ord("A"))
                    time.sleep(0.05)
                    _send_hotkey_vk([], win32con.VK_BACK)
                    _sync_chrome_draft("", _ip_hwnd, _ip_site)
                    res = f"Cleared {_ip_site.title()}'s input box. Ready for your text."
                else:
                    res = f"Failed: {f_info}"
                _log(player, res)
                return res
            from core.search_composition import get_search_composition_manager
            r = get_search_composition_manager().compose_clear(explicit_target=_explicit_search_target)
            res = r.get("message") or r.get("error") or str(r)
            if isinstance(r, dict) and not r.get("ok") and not res.lower().startswith("failed"):
                res = f"Failed: {res}"
            _log(player, res)
            return res

        if action in ("cancel_search", "cancel_compose"):
            from core.search_composition import get_search_composition_manager
            r = get_search_composition_manager().cancel()
            res = r.get("message") or "Cancelled search composition."
            _log(player, res)
            return res

        if action in ("replace_text", "chrome_replace", "replace_search"):
            _ip_hwnd, _ip_site = _active_inpage_app()
            old_t = str(params.get("target") or params.get("old_text") or "")
            new_t = str(params.get("text") or params.get("replacement") or params.get("query") or "")
            occ_raw = params.get("occurrence")
            occ = int(occ_raw) if occ_raw is not None and str(occ_raw).strip() != "" else None
            rep_all = bool(params.get("replace_all", False))
            if _ip_hwnd and _ip_site in ("chatgpt", "claude", "instagram", "gmail", "whatsapp"):
                from core.universal_text_engine import get_universal_text_engine
                r_u = get_universal_text_engine().edit_text(
                    "replace",
                    target=old_t,
                    replacement=new_t,
                    occurrence=occ,
                    replace_all=rep_all,
                    field_role="composer",
                    target_hwnd=_ip_hwnd,
                )
                res = str(r_u.get("message") or r_u.get("error") or r_u)
                if r_u.get("needs_clarification"):
                    res = f"[NEEDS_CLARIFICATION] {res}"
                elif not r_u.get("ok") and not res.lower().startswith("failed"):
                    res = f"Failed: {res}"
                elif r_u.get("ok") and bool(params.get("submit", False)):
                    from core.app_registry import _send_hotkey_vk
                    import win32con
                    _send_hotkey_vk([], win32con.VK_RETURN)
                _log(player, res)
                return res
            from core.search_composition import get_search_composition_manager
            r = get_search_composition_manager().compose_replace(
                new_t,
                old_text=old_t,
                explicit_target=_explicit_search_target,
                submit=bool(params.get("submit", False)),
                occurrence=occ,
                replace_all=rep_all,
            )
            res = r.get("message") or r.get("error") or str(r)
            if isinstance(r, dict) and r.get("needs_clarification"):
                res = f"[NEEDS_CLARIFICATION] {res}"
            elif isinstance(r, dict) and not r.get("ok") and not res.lower().startswith("failed"):
                res = f"Failed: {res}"
            _log(player, res)
            return res

        if action in ("type_and_search", "search"):
            query_str = str(params.get("query") or params.get("text") or "").strip()
            from core.search_composition import get_search_composition_manager, is_placeholder_or_prep_text
            from core.chrome_browser_agent import get_chrome_browser_agent
            scm = get_search_composition_manager()
            if is_placeholder_or_prep_text(query_str):
                if query_str:
                    # User said 'search what I am saying' / 'naan soldradha search pannu' -> focus active search bar & WAIT!
                    r = scm.focus_search_bar(
                        explicit_target=_explicit_search_target,
                        open_youtube=(_explicit_search_target == "youtube"),
                        target_app="chrome" if "chrome" in browser else "auto",
                    )
                else:
                    r = scm.compose_submit(explicit_target=_explicit_search_target)
                res = r.get("message") or r.get("error") or str(r)
                _log(player, res)
                return res
            ctx_now = get_chrome_browser_agent().get_active_page_context()
            if _explicit_search_target in ("youtube", "website") or (not _explicit_search_target and ctx_now.get("site") == "youtube"):
                from core.youtube_agent import get_youtube_agent
                r = get_youtube_agent().search_in_youtube(query_str) if (ctx_now.get("site") == "youtube" or _explicit_search_target == "youtube") else scm.compose_replace(query_str, explicit_target="website", submit=True)
                res = r.get("message") or r.get("error") or str(r)
                _log(player, res)
                return res
            res = _native_chrome_search_or_type(
                query_str,
                submit=True,
                engine=str(params.get("engine") or "google"),
                clear_first=bool(params.get("clear_first", False)),
                mode="submit_only" if not query_str else "auto",
            )
            _log(player, res)
            return res

        if action == "open_chatgpt":
            res = _native_chrome_open_chatgpt()
            _log(player, res)
            return res

        if action in ("chatgpt_type", "chatgpt_search"):
            do_submit = (action == "chatgpt_search") or bool(params.get("submit", False))
            res = _native_chrome_chatgpt_type(
                str(params.get("text") or params.get("query") or ""),
                submit=do_submit,
            )
            _log(player, res)
            return res

        if action in ("type_in_active_site", "type_here", "search_in_active_site", "search_here", "claude_type", "claude_search"):
            from core.universal_text_engine import get_universal_text_engine
            eng = get_universal_text_engine()
            txt_arg = str(params.get("text") or params.get("query") or "")
            if action in ("search_in_active_site", "search_here"):
                r = eng.search_here(txt_arg, explicit_browser_search=False)
            elif action == "claude_search":
                r = eng.enter_text(txt_arg, field_role="composer", submit=True)
            else:
                r = eng.enter_text(txt_arg, field_role="composer" if "claude" in action else "auto", submit=bool(params.get("submit", False)))
            res = str(r.get("message") or r.get("error") or r)
            _log(player, res)
            return res

        if action in ("zoom_in", "zoom_out", "zoom_reset", "zoom_set"):
            from core.chrome_browser_agent import get_chrome_browser_agent
            cba = get_chrome_browser_agent()
            if action == "zoom_in":
                r = cba.zoom_in(int(params.get("amount") or 1))
            elif action == "zoom_out":
                r = cba.zoom_out(int(params.get("amount") or 1))
            elif action == "zoom_reset":
                r = cba.reset_zoom()
            else:
                r = cba.set_zoom_percent(int(params.get("amount") or params.get("value") or 100))
            res = r.get("message") or f"Chrome zoom: {r.get('zoom_percent')}%"
            _log(player, res)
            return res

        if action in ("open_multiple", "open_websites", "open_tabs"):
            from core.chrome_browser_agent import get_chrome_browser_agent
            sites_arg = params.get("websites") or params.get("urls") or params.get("url") or params.get("query") or ""
            r = get_chrome_browser_agent().open_multiple_websites(
                sites_arg,
                reuse_existing=bool(params.get("reuse_existing", True)),
                active_tab_policy=str(params.get("active_tab_policy") or "last"),
            )
            res = r.get("message") or str(r)
            _log(player, res)
            return res

        if action in ("switch_tab", "select_tab", "goto_tab"):
            from core.chrome_browser_agent import get_chrome_browser_agent
            target_tab = str(
                params.get("target") or params.get("site") or params.get("website")
                or params.get("url") or params.get("query") or params.get("text") or ""
            ).strip()
            r = get_chrome_browser_agent().switch_to_tab(target_tab)
            res = r.get("message") or r.get("error") or str(r)
            _log(player, res)
            return res

        if action == "switch_tab_index":
            from core.chrome_browser_agent import get_chrome_browser_agent
            idx = int(params.get("amount") or params.get("number") or 1)
            r = get_chrome_browser_agent().switch_to_tab_by_index(idx)
            res = r.get("message") or r.get("error") or str(r)
            _log(player, res)
            return res

        if action == "list_tabs_structured":
            from core.chrome_browser_agent import get_chrome_browser_agent
            cba = get_chrome_browser_agent()
            tabs = [cba._public_tab_dict(t) for t in cba.list_tabs_structured()]
            res = f"Chrome open tabs ({len(tabs)}): " + " | ".join(
                f"#{t['tab_index']} {'[ACTIVE] ' if t['selected'] else ''}{t['title'][:45]}" for t in tabs
            ) if tabs else "No Chrome tabs detected."
            _log(player, res)
            return res

        if action in ("click_video_number", "click_video_title", "click_pointed_video", "list_visible_videos"):
            from core.youtube_video_clicker import get_youtube_video_clicker
            yc = get_youtube_video_clicker()
            if action == "list_visible_videos":
                r = yc.list_visible_videos()
            elif action == "click_video_number":
                r = yc.click_video_by_number(int(params.get("number") or params.get("amount") or 1))
            elif action == "click_video_title":
                r = yc.click_video_by_title(str(params.get("title") or params.get("query") or params.get("text") or ""))
            else:
                r = yc.click_pointed_video()
            res = r.get("message") or r.get("error") or str(r)
            _log(player, res)
            return res

        if action in ("go_to", "new_tab", "open_tab", "switch_site"):
            raw_url = str(params.get("url") or params.get("query") or "").strip()
            want_new_tab = (action in ("new_tab", "open_tab")) or bool(params.get("new_tab", False))
            if action == "go_to" and not raw_url:
                res = _native_chrome_search_or_type("", submit=False)
                _log(player, res)
                return res
            if want_new_tab and not raw_url:
                from core.app_registry import chrome_tab_action
                res = chrome_tab_action("new_tab")
                _log(player, res)
                return res
            from core.app_registry import OFFICIAL_WEBSITES, open_website_in_chrome
            low_u = raw_url.lower()
            if (low_u == "chatgpt" or "chatgpt.com" in low_u) and not want_new_tab:
                res = _native_chrome_open_chatgpt()
                _log(player, res)
                return res
            if low_u in OFFICIAL_WEBSITES:
                spec = OFFICIAL_WEBSITES[low_u]
                ok, res = open_website_in_chrome(
                    str(spec["url"]),
                    tuple(spec["title_patterns"]),
                    str(spec["display_name"]),
                    new_tab=want_new_tab,
                )
                if ok:
                    _registry.note_native_url(str(spec["url"]))
                    _CHROME_CTX.update({"active_site": low_u, "url": str(spec["url"]), "ts": time.time()})
                _log(player, res)
                return res
            # Direct Chrome navigation: reuse current tab unless new_tab=True (NEVER spawns unwanted extra tabs or Edge!)
            norm_u = _normalize_url(raw_url)
            ok, res = open_website_in_chrome(norm_u, (), raw_url, new_tab=want_new_tab)
            if ok:
                _registry.note_native_url(norm_u)
            _log(player, res)
            return res

        if action in ("scroll", "scroll_until", "scroll_to"):
            from core.input_control_agent import get_input_control_agent
            inp = get_input_control_agent()
            direction = str(params.get("direction") or "down").strip().lower()
            until_target = str(params.get("target") or params.get("until") or params.get("text") or "").strip()
            container = str(params.get("container") or params.get("region") or "").strip()
            if until_target:
                r = inp.scroll_until_visible(
                    until_target,
                    direction=direction,
                    container=container,
                    click_when_found=bool(params.get("click", False)),
                )
            else:
                raw_amt = int(params.get("amount") or 5)
                notches = max(1, min(20, raw_amt // 100 if raw_amt > 25 else raw_amt))
                r = inp.scroll_smart(direction=direction, amount=notches, container=container)
            res = r.message or "Scrolled."
            _log(player, res)
            return res

        if action == "type" and not params.get("selector"):
            ctx_site = _CHROME_CTX.get("active_site", "")
            ctx_fresh = (time.time() - float(_CHROME_CTX.get("ts", 0.0))) < 300.0
            cg_hwnd, _ = _switch_to_chrome_tab(("chatgpt",)) if (ctx_site == "chatgpt" and ctx_fresh) else (0, "")
            if cg_hwnd:
                res = _native_chrome_chatgpt_type(
                    str(params.get("text") or ""),
                    submit=bool(params.get("submit", False)),
                )
                _log(player, res)
                return res
            res = _native_chrome_search_or_type(
                str(params.get("text") or params.get("query") or ""),
                submit=bool(params.get("submit", False)),
            )
            _log(player, res)
            return res

        if action == "press":
            ctx_fresh = (time.time() - float(_CHROME_CTX.get("ts", 0.0))) < 300.0
            if ctx_fresh or not _registry.has(browser):
                from core.app_registry import _force_foreground, _send_hotkey_vk
                import win32con
                hwnd, _t = _ensure_chrome_ready(timeout_s=5.0)
                if hwnd:
                    _force_foreground(hwnd)
                    time.sleep(0.06)
                    key_low = str(params.get("key") or "enter").strip().lower()
                    vk_map = {
                        "enter": win32con.VK_RETURN,
                        "return": win32con.VK_RETURN,
                        "escape": win32con.VK_ESCAPE,
                        "esc": win32con.VK_ESCAPE,
                        "tab": win32con.VK_TAB,
                        "backspace": win32con.VK_BACK,
                        "f5": win32con.VK_F5,
                    }
                    vk = vk_map.get(key_low, win32con.VK_RETURN)
                    _send_hotkey_vk([], vk)
                    res = f"Pressed '{key_low}' in Chrome."
                    _log(player, res)
                    return res

        # ── Native Real-Chrome Interactive Actions (NEVER spawn Playwright for Windows Chrome!) ──
        if action in ("back", "go_back", "forward", "go_forward", "reload", "refresh",
                      "close_tab", "close_active_tab", "close_current_tab", "close_all_tabs", "close_website", "next_tab", "prev_tab",
                      "previous_tab", "list_tabs"):
            from core.chrome_browser_agent import get_chrome_browser_agent
            from core.app_registry import chrome_tab_action, OFFICIAL_WEBSITES
            cba = get_chrome_browser_agent()
            if action in ("back", "go_back"):
                r = cba.browser_action("back")
                res = r.get("message") or r.get("error") or "Navigated back in Chrome."
            elif action in ("forward", "go_forward"):
                r = cba.browser_action("forward")
                res = r.get("message") or r.get("error") or "Navigated forward in Chrome."
            elif action in ("reload", "refresh"):
                r = cba.browser_action("reload")
                res = r.get("message") or r.get("error") or "Reloaded active Chrome tab."
            else:
                norm_act = "prev_tab" if action == "previous_tab" else ("close_tab" if action in ("close_active_tab", "close_current_tab") else action)
                site_name = str(params.get("site") or params.get("website") or params.get("query") or params.get("url") or "").strip()
                title_pats: tuple[str, ...] = ()
                if site_name.lower() in OFFICIAL_WEBSITES:
                    title_pats = tuple(OFFICIAL_WEBSITES[site_name.lower()]["title_patterns"])
                res = chrome_tab_action(
                    norm_act,
                    url=params.get("url", ""),
                    website_name=site_name,
                    title_patterns=title_pats,
                )
            _log(player, res)
            return res

        if action in ("click", "smart_click", "click_target", "click_visible", "click_element", "invoke_control"):
            from core.chrome_browser_agent import get_chrome_browser_agent
            from core.input_control_agent import get_input_control_agent
            # Skip ensure_open_and_ready overhead (~80-150ms) when Chrome is ALREADY foreground!
            _fg_is_chrome = False
            try:
                import win32gui
                _fg_t = (win32gui.GetWindowText(win32gui.GetForegroundWindow()) or "").lower()
                if "google chrome" in _fg_t:
                    _fg_is_chrome = True
            except Exception:
                pass
            if not _fg_is_chrome:
                cba = get_chrome_browser_agent()
                cba.ensure_open_and_ready()
            desc = str(params.get("description") or params.get("text") or params.get("target") or params.get("goal") or params.get("selector") or "").strip()
            region = str(params.get("region") or "").strip()
            _desc_low = desc.lower().strip(" .!?")
            if _desc_low in (
                "h3", "a h3", "first result", "first website", "first website result", "first link",
                "that website", "the website", "website", "open that website", "click that website",
                "website on screen", "open website", "click website", "that site", "this website",
                "that link", "first web site",
            ):
                desc = "first visible website search result link"
            # Fast YouTube Skip Ad redirect when LLM calls browser_control(click_target, 'Skip Ad button')
            if any(k in desc.lower() for k in ("skip ad", "skip ads", "skip button")):
                try:
                    from core.youtube_agent import get_youtube_agent
                    sr = get_youtube_agent().skip_ad()
                    res = sr.get("message") or sr.get("error") or str(sr)
                    _log(player, res)
                    return res
                except Exception:
                    pass
            if not desc:
                res = "Could not click: specify what text, button, link, image, or thumbnail to click."
                _log(player, res)
                return res
            inp = get_input_control_agent()
            r = inp.find_and_interact_anywhere(desc, verify_change=True, region=region)
            res = getattr(r, "message", None) or str(r)
            if hasattr(r, "ok") and not r.ok:
                err_msg = getattr(r, "error", None) or res
                res = f"Failed: {err_msg}"
            _log(player, res)
            return res

        if action in ("get_url", "get_text", "page_context"):
            from core.chrome_browser_agent import get_chrome_browser_agent
            cba = get_chrome_browser_agent()
            ctx = cba.get_active_page_context()
            if action == "get_url":
                res = ctx.get("url") or ctx.get("title") or "Could not read active Chrome URL."
            elif action == "page_context":
                import json as _json
                res = _json.dumps(ctx, ensure_ascii=False)
            else:
                from core.screen_intelligence_agent import get_screen_intelligence_agent
                snap = get_screen_intelligence_agent().capture(mode="active_window", include_uia=True, include_ocr=True, include_cv=False)
                res = snap.visible_text_joined(120) or ctx.get("title") or "No visible text captured."
            _log(player, res)
            return res

        # Guard: never fall through to Playwright .jarvis_profiles/chrome for unrecognized Chrome actions
        if action not in ("switch", "list_browsers", "close_all", "close_browser", "screenshot", "fill", "press", "wait", "eval", "pdf", "cookies"):
            res = f"Failed: Unsupported Chrome action '{action}'. Use native Chrome/YouTube or desktop cursor tools."
            _log(player, res)
            return res

    if action == "switch":
        target = browser or params.get("target", "").lower().strip()
        result = _registry.switch(target) if target else "Please specify a browser."
        _log(player, result)
        return result

    if action == "list_browsers":
        result = _registry.list_sessions()
        _log(player, result)
        return result

    if action == "close_all":
        result = _registry.close_all()
        if _OS == "Windows" and (not browser or "chrome" in browser):
            from core.app_registry import close_application
            result = close_application("chrome", force=bool(params.get("force", False)))
        _log(player, result)
        return result

    if action == "close":
        target = browser or _registry._active_browser or "chrome"
        if _registry.has(target):
            result = _registry.close_one(target)
        elif _OS == "Windows":
            from core.app_registry import close_application
            result = close_application(target, force=bool(params.get("force", False)))
        else:
            result = _registry.close_one(target)
        _log(player, result)
        return result

    # ── Native Windows Chrome tab management (works on real Chrome windows!) ──
    if _OS == "Windows" and not _registry.has(browser) and action in (
        "close_tab", "close_all_tabs", "close_website", "next_tab", "prev_tab",
        "previous_tab", "reload", "refresh", "list_tabs",
    ):
        from core.app_registry import chrome_tab_action, OFFICIAL_WEBSITES
        norm_act = "prev_tab" if action == "previous_tab" else ("reload" if action == "refresh" else action)
        site_name = str(params.get("site") or params.get("website") or params.get("query") or params.get("url") or "").strip()
        title_pats: tuple[str, ...] = ()
        if site_name.lower() in OFFICIAL_WEBSITES:
            title_pats = tuple(OFFICIAL_WEBSITES[site_name.lower()]["title_patterns"])
        result = chrome_tab_action(
            norm_act,
            url=params.get("url", ""),
            website_name=site_name,
            title_patterns=title_pats,
        )
        _log(player, result)
        return result

    # ── Navigation is ALWAYS native ──────────────────────────────────────────
    # go_to / search / new_tab open the site in the user's own browser —
    # their own profile, logged-in accounts and start page; exactly as if the
    # user had opened it themselves. A controlled window with about:blank never
    # opens here. The only exception: if an automation flow is already running,
    # navigation continues in that window (so multi-step tasks aren't split).
    if action in ("go_to", "search", "new_tab"):
        if _registry.has(browser):
            sess = _registry.get(browser)
            try:
                if action == "search":
                    result = sess.run(sess.search(params.get("query", ""),
                                                  params.get("engine", "google")))
                elif action == "new_tab":
                    result = sess.run(sess.new_tab(params.get("url", "")))
                else:
                    result = sess.run(sess.go_to(params.get("url", "")))
            except concurrent.futures.TimeoutError:
                result = f"Browser action '{action}' timed out (60s)."
            except Exception as e:
                result = f"Browser error ({action}): {e}"
            _log(player, result)
            return result

        if action == "search":
            query_str = str(params.get("query") or params.get("text") or "").strip()
            if _OS == "Windows" and (not browser or "chrome" in browser.lower()):
                result = _native_chrome_search_or_type(
                    query_str,
                    submit=True,
                    engine=str(params.get("engine") or "google"),
                )
                _log(player, result)
                return result
            base    = _SEARCH_ENGINES.get(params.get("engine", "google").lower(),
                                          _SEARCH_ENGINES["google"])
            nav_url = base + query_str.replace(" ", "+")
        else:
            raw_url = params.get("url", "").strip()
            if _OS == "Windows" and raw_url:
                from core.app_registry import OFFICIAL_WEBSITES, open_website_in_chrome
                low_u = raw_url.lower()
                if low_u == "chatgpt" or "chatgpt.com" in low_u:
                    result = _native_chrome_open_chatgpt()
                    _log(player, result)
                    return result
                if low_u in OFFICIAL_WEBSITES:
                    spec = OFFICIAL_WEBSITES[low_u]
                    ok, result = open_website_in_chrome(
                        str(spec["url"]),
                        tuple(spec["title_patterns"]),
                        str(spec["display_name"]),
                    )
                    if ok:
                        _registry.note_native_url(str(spec["url"]))
                        _CHROME_CTX.update({"active_site": low_u, "url": str(spec["url"]), "ts": time.time()})
                    _log(player, result)
                    return result
            nav_url = raw_url

        if _OS == "Windows" and action == "new_tab" and not nav_url:
            from core.app_registry import chrome_tab_action
            result = chrome_tab_action("new_tab")
            _log(player, result)
            return result

        result = _open_native(nav_url, browser or ("chrome" if _OS == "Windows" else None))
        if result.startswith("Opened") and nav_url:
            _registry.note_native_url(_normalize_url(nav_url))
        _log(player, result)
        return result

    # ── Interactive actions (click/type/read…) ───────────────────────────────
    # These require a physically controllable browser; the automation window
    # only opens here, and as soon as it opens it goes to the user's last
    # navigated page — it doesn't sit on a blank page.
    try:
        sess = _registry.get(browser)
    except Exception as e:
        result = f"Could not start browser session: {e}"
        _log(player, result)
        return result

    try:
        last = _registry.pop_native_url()
        if last:
            try:
                sess.run(sess.go_to(last))
            except Exception as e:
                print(f"[Browser] Could not resume last page ({last}): {e}")

        if action == "click":
            result = sess.run(sess.click(params.get("selector"), params.get("text")))
        elif action == "type":
            result = sess.run(sess.type_text(
                params.get("selector"), params.get("text", ""), params.get("clear_first", True)))
        elif action == "scroll":
            result = sess.run(sess.scroll(params.get("direction", "down"), int(params.get("amount", 500))))
        elif action == "fill_form":
            result = sess.run(sess.fill_form(params.get("fields", {})))
        elif action == "smart_click":
            result = sess.run(sess.smart_click(params.get("description", "")))
        elif action == "smart_type":
            result = sess.run(sess.smart_type(params.get("description", ""), params.get("text", "")))
        elif action == "get_text":
            result = sess.run(sess.get_text())
        elif action == "get_url":
            result = sess.run(sess.get_url())
        elif action == "press":
            result = sess.run(sess.press(params.get("key", "Enter")))
        elif action == "close_tab":
            result = sess.run(sess.close_tab())
        elif action == "screenshot":
            result = sess.run(sess.screenshot(params.get("path")))
        elif action == "back":
            result = sess.run(sess.back())
        elif action == "forward":
            result = sess.run(sess.forward())
        elif action == "reload":
            result = sess.run(sess.reload())
        else:
            result = f"Unknown browser action: '{action}'"

    except concurrent.futures.TimeoutError:
        result = f"Browser action '{action}' timed out (60s)."
    except Exception as e:
        result = f"Browser error ({action}): {e}"

    _log(player, result)
    return result


def _log(player, text: str):
    short = str(text)[:80]
    print(f"[Browser] {short}")
    if player:
        player.write_log(f"[browser] {short[:60]}")


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "browser_control",
    "description": (
        "Controls Google Chrome (and other browsers) natively on Windows. "
        "USE DIRECT SINGLE-CALL ACTIONS: "
        "(1) Opening MULTIPLE websites in separate Chrome tabs concurrently: action='open_multiple', browser='chrome', websites=['youtube', 'whatsapp', 'instagram', 'chatgpt']. "
        "(2) Switching to an existing Chrome tab: action='switch_tab', browser='chrome', target='youtube'. "
        "(3) Typing into Chrome search bar WITHOUT erasing previous text (DEFAULT): action='type_only', browser='chrome', text='<X>', clear_first=false. Pass clear_first=true ONLY if the user explicitly says delete/erase/clear previous text! "
        "(4) Continuing / appending text to what is ALREADY typed in Chrome (e.g. 'continue writing and what is python', 'add ...', 'and ...'): ALWAYS call action='append', browser='chrome', text='<X>' (optional submit=true if user also says search!). "
        "(5) Submitting / searching whatever is ALREADY typed in Chrome ('search pannu', 'search it', 'submit', 'press enter'): call action='submit', browser='chrome'. "
        "(6) Explicitly clearing/erasing Chrome's search bar ONLY when user asks to delete/erase: call action='clear_bar', browser='chrome'. "
        "(7) Targeted single-word replacement (NO Ctrl+A, preserves surrounding text, asks on duplicate matches!) across ChatGPT, Claude, YouTube, Google, Instagram, Gmail, WhatsApp Web, AND Chrome's address bar: action='replace_text', browser='chrome', target='<old>', text='<new>' (optional occurrence, replace_all, search_target='address_bar'|'youtube'|'website'). "
        "(8) Full new search in Chrome: action='search', browser='chrome', query='<X>'. "
        "(9) ChatGPT in Chrome: action='open_chatgpt', 'chatgpt_type', or 'chatgpt_search'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "open_multiple | switch_tab | switch_tab_index | list_tabs_structured | focus_search_bar | go_to | search | type_only | append | submit | clear_bar | replace_text | cancel_search | open_chatgpt | chatgpt_type | chatgpt_search | click_video_number | click_video_title | click_pointed_video | list_visible_videos | click | click_target | type | scroll | fill_form | smart_click | smart_type | get_text | get_url | press | new_tab | close_tab | close_website | close_all_tabs | close_chrome_window | minimize_chrome | restore_chrome | switch_chrome_window | next_tab | prev_tab | reload | list_tabs | screenshot | back | forward | switch | list_browsers | close | close_all"
            },
            "websites": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "List of websites to open concurrently in separate Chrome tabs for action='open_multiple' (e.g. ['youtube', 'whatsapp', 'instagram', 'chatgpt'])."
            },
            "target": {
                "type": "STRING",
                "description": "Target website or tab title for action='switch_tab' (e.g. 'youtube', 'instagram', 'whatsapp', 'chatgpt')."
            },
            "number": {
                "type": "INTEGER",
                "description": "1-based visible video index for action='click_video_number' (e.g. 3 for 'third video')."
            },
            "title": {
                "type": "STRING",
                "description": "Exact or partial video title for action='click_video_title'."
            },
            "search_target": {
                "type": "STRING",
                "description": "Optional explicit target field for type_only/append/replace_text: address_bar | youtube | website"
            },
            "occurrence": {
                "type": "INTEGER",
                "description": "1-based match index when replacing a word that occurs multiple times"
            },
            "replace_all": {
                "type": "BOOLEAN",
                "description": "Only true when user explicitly asks to replace all occurrences"
            },
            "browser": {
                "type": "STRING",
                "description": "Target browser: chrome | edge | firefox | opera | operagx | brave | vivaldi | safari. Omit to use the currently active browser."
            },
            "url": {
                "type": "STRING",
                "description": "URL for go_to / new_tab action"
            },
            "query": {
                "type": "STRING",
                "description": "Search query for search action"
            },
            "engine": {
                "type": "STRING",
                "description": "Search engine: google | bing | duckduckgo | yandex (default: google)"
            },
            "selector": {
                "type": "STRING",
                "description": "CSS selector for click/type"
            },
            "text": {
                "type": "STRING",
                "description": "Text to click or type"
            },
            "description": {
                "type": "STRING",
                "description": "Element description for smart_click/smart_type"
            },
            "direction": {
                "type": "STRING",
                "description": "up | down for scroll"
            },
            "amount": {
                "type": "INTEGER",
                "description": "Scroll amount in pixels (default: 500)"
            },
            "key": {
                "type": "STRING",
                "description": "Key name for press action (e.g. Enter, Escape, F5)"
            },
            "path": {
                "type": "STRING",
                "description": "Save path for screenshot"
            },
            "incognito": {
                "type": "BOOLEAN",
                "description": "Open in private/incognito mode"
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Clear existing text before typing. Defaults to FALSE for type_only/append so previous text is NEVER erased unless the user explicitly says delete/erase/clear."
            },
            "submit": {
                "type": "BOOLEAN",
                "description": "If true, presses Enter after appending/replacing text in Chrome."
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": browser_control,
}
