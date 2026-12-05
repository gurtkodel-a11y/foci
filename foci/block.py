"""Hosts-file based browser redirect. Cross-platform: Windows and macOS/Linux."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from foci.config import BlocklistConfig

# Markers that delimit Foci's section in the hosts file.
# Chosen to be unambiguous and not collide with anything a user would write.
_FOCI_BEGIN = "# --- foci begin ---"
_FOCI_END = "# --- foci end ---"

# Regex that matches the entire Foci section, including surrounding blank lines.
_SECTION_RE = re.compile(
    r"\n*" + re.escape(_FOCI_BEGIN) + r".*?" + re.escape(_FOCI_END) + r"\n?",
    re.DOTALL,
)


# ---------------------------------------------------------------------------
# Platform detection
# ---------------------------------------------------------------------------

def hosts_path() -> Path:
    """Return the hosts file path for the current platform."""
    if sys.platform == "win32":
        return Path(r"C:\Windows\System32\drivers\etc\hosts")
    return Path("/etc/hosts")  # macOS and Linux


def is_elevated() -> bool:
    """Return True if the current process has the privileges needed to edit the hosts file."""
    if sys.platform == "win32":
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.getuid() == 0  # macOS / Linux


def elevation_hint() -> str:
    """Return a human-readable hint for how to gain elevated privileges."""
    if sys.platform == "win32":
        return (
            "Open a Command Prompt or PowerShell as Administrator "
            "(right-click the terminal icon → 'Run as administrator'), then re-run the command."
        )
    return "Re-run with: sudo foci block apply"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def apply_block(blocklist: BlocklistConfig) -> int:
    """
    Write Foci's redirect entries into the hosts file.
    Replaces any existing Foci section. Returns the number of domains written.
    Raises PermissionError if not running with sufficient privileges.
    """
    _require_elevation()

    domains = blocked_domains(blocklist)

    # Both address families: with only an IPv4 entry, a browser can still resolve the
    # site's IPv6 address through real DNS and connect to it directly.
    block_lines = [_FOCI_BEGIN]
    for domain in domains:
        block_lines.append(f"127.0.0.1 {domain}")
        block_lines.append(f"::1 {domain}")
    block_lines.append(_FOCI_END)

    existing = _read_hosts()
    cleaned = _remove_section(existing)
    new_content = cleaned.rstrip("\n") + "\n\n" + "\n".join(block_lines) + "\n"

    _write_hosts(new_content)
    flush_dns_cache()
    return len(domains)


def blocked_domains(blocklist: BlocklistConfig) -> list[str]:
    """
    Domains that get redirected: the configured list minus the whitelist.
    Hosts files don't support wildcards, so a bare domain also gets its www. form
    (and vice versa); a whitelisted name is never added back this way.
    """
    whitelist = {d.lower() for d in blocklist.whitelist}
    domains: set[str] = set()
    for raw in blocklist.blocked:
        d = raw.strip().lower()
        if not d or d in whitelist:
            continue
        domains.add(d)
        if d.startswith("www."):
            counterpart = d[4:]
        elif d.count(".") == 1:
            counterpart = "www." + d
        else:
            continue  # subdomains like music.youtube.com have no counterpart
        if counterpart not in whitelist:
            domains.add(counterpart)
    return sorted(domains)


def flush_dns_cache() -> None:
    """Best-effort: make the OS resolver notice the hosts file change straight away."""
    if sys.platform == "darwin":
        commands = [["dscacheutil", "-flushcache"], ["killall", "-HUP", "mDNSResponder"]]
    elif sys.platform == "win32":
        commands = [["ipconfig", "/flushdns"]]
    else:
        return
    for cmd in commands:
        try:
            subprocess.run(cmd, capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def check_resolution(domains: list[str]) -> dict[str, list[str]]:
    """
    Ask the system resolver what each domain currently resolves to, for both address
    families. Returns {domain: [addresses]}; an empty list means it didn't resolve.
    """
    import socket  # noqa: PLC0415

    results: dict[str, list[str]] = {}
    for domain in domains:
        addrs: list[str] = []
        try:
            for info in socket.getaddrinfo(domain, 80, type=socket.SOCK_STREAM):
                ip = info[4][0]
                if ip not in addrs:
                    addrs.append(ip)
        except socket.gaierror:
            pass
        results[domain] = addrs
    return results


def landing_server_listening(port: int = 80, host: str = "127.0.0.1") -> bool:
    """True if something accepts connections where blocked sites are redirected to."""
    import socket  # noqa: PLC0415

    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def _real_home() -> Path:
    """The invoking user's home, even when run through sudo."""
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and sys.platform != "win32":
        return Path(os.path.expanduser(f"~{sudo_user}"))
    return Path.home()


def _app_data_roots() -> list[Path]:
    home = _real_home()
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support"]
    if sys.platform == "win32":
        return [Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local")),
                Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))]
    return [home / ".config", home / ".mozilla"]


def browser_dns_findings() -> list[str]:
    """
    Read-only look at browser settings known to route around the hosts file.
    Returns human-readable findings; empty if nothing suspicious was found (which is
    not proof: Firefox's default in some regions is DoH on without any saved setting).
    """
    findings: list[str] = []
    roots = _app_data_roots()

    chrome_like = [
        ("Chrome", ["Google/Chrome", "google-chrome", "Google/Chrome/User Data"]),
        ("Edge", ["Microsoft Edge", "microsoft-edge", "Microsoft/Edge/User Data"]),
        ("Brave", ["BraveSoftware/Brave-Browser", "BraveSoftware/Brave-Browser/User Data"]),
    ]
    for name, subdirs in chrome_like:
        for root in roots:
            for sub in subdirs:
                try:
                    state = json.loads((root / sub / "Local State").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if (state.get("dns_over_https") or {}).get("mode") == "secure":
                    findings.append(f"{name}: 'Use secure DNS' is set to a fixed provider.")

    firefox_dirs = [r / "Mozilla/Firefox/Profiles" for r in roots] + \
                   [r / "Firefox/Profiles" for r in roots] + [r / "firefox" for r in roots]
    for base in firefox_dirs:
        try:
            profiles = [p for p in base.iterdir() if p.is_dir()]
        except OSError:
            continue
        for prof in profiles:
            try:
                prefs = (prof / "prefs.js").read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for line in prefs.splitlines():
                if 'user_pref("network.trr.mode"' in line:
                    value = line.split(",", 1)[1].strip().rstrip(");").strip()
                    if value in ("2", "3"):
                        findings.append(
                            f"Firefox profile {prof.name}: DNS over HTTPS is on "
                            f"(network.trr.mode = {value})."
                        )
    return findings


def remove_block() -> bool:
    """
    Remove Foci's section from the hosts file.
    Returns True if a section was found and removed, False if nothing was there.
    Raises PermissionError if not elevated.
    """
    _require_elevation()

    existing = _read_hosts()
    cleaned = _remove_section(existing)

    if cleaned == existing:
        return False

    _write_hosts(cleaned.rstrip("\n") + "\n")
    flush_dns_cache()
    return True


def active_blocked_domains() -> list[str]:
    """
    Read the hosts file and return the domains currently blocked by Foci.
    Does not require elevation (read-only).
    """
    content = _read_hosts()
    in_section = False
    domains: list[str] = []

    for line in content.splitlines():
        stripped = line.strip()
        if stripped == _FOCI_BEGIN:
            in_section = True
            continue
        if stripped == _FOCI_END:
            break
        if in_section and stripped.startswith("127.0.0.1 "):
            domains.append(stripped[len("127.0.0.1 "):].strip())

    return domains


def has_foci_section() -> bool:
    """Return True if the hosts file currently contains a Foci block section."""
    return _FOCI_BEGIN in _read_hosts()


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _require_elevation() -> None:
    if not is_elevated():
        raise PermissionError(
            f"Editing the hosts file requires elevated privileges.\n{elevation_hint()}"
        )


def _read_hosts() -> str:
    path = hosts_path()
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Windows hosts files are sometimes saved as ANSI/Latin-1
        return path.read_text(encoding="latin-1")


def _write_hosts(content: str) -> None:
    hosts_path().write_text(content, encoding="utf-8")


def _remove_section(content: str) -> str:
    """Strip the Foci section (and surrounding blank lines) from a hosts file string."""
    return _SECTION_RE.sub("", content)
