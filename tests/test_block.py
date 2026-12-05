"""Tests for foci.block — uses a temporary hosts file, no real system modification."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from foci.config import BlocklistConfig
from foci.block import (
    active_blocked_domains,
    apply_block,
    has_foci_section,
    remove_block,
    _remove_section,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

EXISTING_HOSTS = """\
127.0.0.1 localhost
::1       localhost
# Some comment
192.168.1.1 mydevice
"""

HOSTS_WITH_FOCI = """\
127.0.0.1 localhost
::1       localhost

# --- foci begin ---
127.0.0.1 reddit.com
127.0.0.1 www.reddit.com
127.0.0.1 youtube.com
# --- foci end ---
"""

SIMPLE_BLOCKLIST = BlocklistConfig(
    blocked=["youtube.com", "www.youtube.com", "reddit.com", "www.reddit.com"],
    whitelist=[],
)

BLOCKLIST_WITH_WHITELIST = BlocklistConfig(
    blocked=["youtube.com", "www.youtube.com", "reddit.com", "www.reddit.com"],
    whitelist=["reddit.com", "www.reddit.com"],
)


def patched_hosts(tmp_path: Path, content: str = EXISTING_HOSTS):
    """Return a context manager that redirects hosts_path() to a temp file."""
    fake = tmp_path / "hosts"
    fake.write_text(content, encoding="utf-8")
    return patch("foci.block.hosts_path", return_value=fake)


def elevated():
    """Context manager that pretends we have admin privileges."""
    return patch("foci.block.is_elevated", return_value=True)


# ---------------------------------------------------------------------------
# _remove_section (pure string operation — no I/O)
# ---------------------------------------------------------------------------

class TestRemoveSection:
    def test_removes_foci_block(self):
        result = _remove_section(HOSTS_WITH_FOCI)
        assert "# --- foci begin ---" not in result
        assert "# --- foci end ---" not in result
        assert "127.0.0.1 youtube.com" not in result

    def test_preserves_other_content(self):
        result = _remove_section(HOSTS_WITH_FOCI)
        assert "127.0.0.1 localhost" in result

    def test_noop_on_hosts_without_section(self):
        result = _remove_section(EXISTING_HOSTS)
        assert result == EXISTING_HOSTS


# ---------------------------------------------------------------------------
# apply_block
# ---------------------------------------------------------------------------

class TestApplyBlock:
    def test_writes_blocked_domains(self, tmp_path):
        with patched_hosts(tmp_path), elevated():
            count = apply_block(SIMPLE_BLOCKLIST)

        content = (tmp_path / "hosts").read_text()
        assert "127.0.0.1 youtube.com" in content
        assert "127.0.0.1 reddit.com" in content
        assert count == 4

    def test_respects_whitelist(self, tmp_path):
        with patched_hosts(tmp_path), elevated():
            count = apply_block(BLOCKLIST_WITH_WHITELIST)

        content = (tmp_path / "hosts").read_text()
        assert "127.0.0.1 youtube.com" in content
        assert "127.0.0.1 reddit.com" not in content
        assert count == 2

    def test_preserves_existing_entries(self, tmp_path):
        with patched_hosts(tmp_path), elevated():
            apply_block(SIMPLE_BLOCKLIST)

        content = (tmp_path / "hosts").read_text()
        assert "192.168.1.1 mydevice" in content

    def test_replaces_previous_foci_section(self, tmp_path):
        with patched_hosts(tmp_path, HOSTS_WITH_FOCI), elevated():
            apply_block(SIMPLE_BLOCKLIST)

        content = (tmp_path / "hosts").read_text()
        # Should appear exactly once (not duplicated)
        assert content.count("# --- foci begin ---") == 1

    def test_raises_without_elevation(self, tmp_path):
        with patched_hosts(tmp_path), patch("foci.block.is_elevated", return_value=False):
            with pytest.raises(PermissionError):
                apply_block(SIMPLE_BLOCKLIST)

    def test_domains_sorted(self, tmp_path):
        with patched_hosts(tmp_path), elevated():
            apply_block(SIMPLE_BLOCKLIST)

        content = (tmp_path / "hosts").read_text()
        lines = [l for l in content.splitlines() if l.startswith("127.0.0.1 ")]
        domains = [l.split()[1] for l in lines]
        assert domains == sorted(domains)


# ---------------------------------------------------------------------------
# remove_block
# ---------------------------------------------------------------------------

class TestRemoveBlock:
    def test_removes_existing_section(self, tmp_path):
        with patched_hosts(tmp_path, HOSTS_WITH_FOCI), elevated():
            result = remove_block()

        assert result is True
        content = (tmp_path / "hosts").read_text()
        assert "# --- foci begin ---" not in content
        assert "127.0.0.1 youtube.com" not in content

    def test_returns_false_when_no_section(self, tmp_path):
        with patched_hosts(tmp_path, EXISTING_HOSTS), elevated():
            result = remove_block()

        assert result is False

    def test_preserves_other_entries(self, tmp_path):
        with patched_hosts(tmp_path, HOSTS_WITH_FOCI), elevated():
            remove_block()

        content = (tmp_path / "hosts").read_text()
        assert "127.0.0.1 localhost" in content

    def test_raises_without_elevation(self, tmp_path):
        with patched_hosts(tmp_path, HOSTS_WITH_FOCI), \
             patch("foci.block.is_elevated", return_value=False):
            with pytest.raises(PermissionError):
                remove_block()


# ---------------------------------------------------------------------------
# active_blocked_domains / has_foci_section
# ---------------------------------------------------------------------------

class TestActiveBlockedDomains:
    def test_reads_active_domains(self, tmp_path):
        with patched_hosts(tmp_path, HOSTS_WITH_FOCI):
            domains = active_blocked_domains()

        assert "youtube.com" in domains
        assert "reddit.com" in domains

    def test_empty_when_no_section(self, tmp_path):
        with patched_hosts(tmp_path, EXISTING_HOSTS):
            assert active_blocked_domains() == []

    def test_has_foci_section_true(self, tmp_path):
        with patched_hosts(tmp_path, HOSTS_WITH_FOCI):
            assert has_foci_section() is True

    def test_has_foci_section_false(self, tmp_path):
        with patched_hosts(tmp_path, EXISTING_HOSTS):
            assert has_foci_section() is False


# ---------------------------------------------------------------------------
# Round-trip: apply then remove leaves hosts file clean
# ---------------------------------------------------------------------------

class TestRoundTrip:
    def test_apply_then_remove_restores_original(self, tmp_path):
        original = EXISTING_HOSTS
        with patched_hosts(tmp_path, original), elevated():
            apply_block(SIMPLE_BLOCKLIST)
            remove_block()

        result = (tmp_path / "hosts").read_text()
        # All original content should still be there
        for line in original.splitlines():
            assert line in result
        # And no Foci remnants
        assert "# --- foci" not in result


# ---------------------------------------------------------------------------
# IPv6, variants, DNS flush, resolution check
# ---------------------------------------------------------------------------

from foci.block import blocked_domains, check_resolution, flush_dns_cache


class TestBlockedDomains:
    def test_adds_www_and_bare_counterparts(self):
        bl = BlocklistConfig(blocked=["youtube.com"], whitelist=[])
        assert blocked_domains(bl) == ["www.youtube.com", "youtube.com"]
        bl = BlocklistConfig(blocked=["www.reddit.com"], whitelist=[])
        assert blocked_domains(bl) == ["reddit.com", "www.reddit.com"]

    def test_subdomains_are_not_expanded(self):
        bl = BlocklistConfig(blocked=["music.youtube.com"], whitelist=[])
        assert blocked_domains(bl) == ["music.youtube.com"]

    def test_whitelist_wins_over_expansion(self):
        bl = BlocklistConfig(blocked=["youtube.com"], whitelist=["www.youtube.com"])
        assert blocked_domains(bl) == ["youtube.com"]

    def test_case_and_whitespace_normalised(self):
        bl = BlocklistConfig(blocked=[" YouTube.com "], whitelist=[])
        assert "youtube.com" in blocked_domains(bl)


class TestApplyWritesBothFamilies:
    def test_ipv4_and_ipv6_lines(self, tmp_path):
        hosts = tmp_path / "hosts"
        hosts.write_text(EXISTING_HOSTS)
        with patch("foci.block.hosts_path", return_value=hosts), \
             patch("foci.block.is_elevated", return_value=True), \
             patch("foci.block.flush_dns_cache") as flush:
            apply_block(BlocklistConfig(blocked=["youtube.com"], whitelist=[]))
        text = hosts.read_text()
        for host in ("youtube.com", "www.youtube.com"):
            assert f"127.0.0.1 {host}\n" in text
            assert f"::1 {host}\n" in text
        flush.assert_called_once()

    def test_active_domains_not_duplicated_by_ipv6_lines(self, tmp_path):
        hosts = tmp_path / "hosts"
        hosts.write_text(EXISTING_HOSTS)
        with patch("foci.block.hosts_path", return_value=hosts), \
             patch("foci.block.is_elevated", return_value=True), \
             patch("foci.block.flush_dns_cache"):
            apply_block(BlocklistConfig(blocked=["youtube.com"], whitelist=[]))
            assert active_blocked_domains() == ["www.youtube.com", "youtube.com"]

    def test_remove_flushes_and_cleans_both_families(self, tmp_path):
        hosts = tmp_path / "hosts"
        hosts.write_text(EXISTING_HOSTS)
        with patch("foci.block.hosts_path", return_value=hosts), \
             patch("foci.block.is_elevated", return_value=True), \
             patch("foci.block.flush_dns_cache") as flush:
            apply_block(BlocklistConfig(blocked=["youtube.com"], whitelist=[]))
            assert remove_block() is True
        assert "youtube" not in hosts.read_text()
        assert flush.call_count == 2


class TestFlushDns:
    def test_macos_commands(self):
        with patch("foci.block.sys.platform", "darwin"), \
             patch("foci.block.subprocess.run") as run:
            flush_dns_cache()
        cmds = [c.args[0][0] for c in run.call_args_list]
        assert cmds == ["dscacheutil", "killall"]

    def test_missing_tool_is_ignored(self):
        with patch("foci.block.sys.platform", "darwin"), \
             patch("foci.block.subprocess.run", side_effect=FileNotFoundError):
            flush_dns_cache()  # must not raise

    def test_linux_does_nothing(self):
        with patch("foci.block.sys.platform", "linux"), \
             patch("foci.block.subprocess.run") as run:
            flush_dns_cache()
        run.assert_not_called()


class TestCheckResolution:
    def test_collects_addresses_and_handles_failures(self):
        import socket

        def fake(host, port, type=0):
            if host == "gone.example":
                raise socket.gaierror("nope")
            return [(2, 1, 6, "", ("127.0.0.1", 80)), (10, 1, 6, "", ("::1", 80, 0, 0)),
                    (2, 1, 6, "", ("127.0.0.1", 80))]

        with patch("socket.getaddrinfo", side_effect=fake):
            res = check_resolution(["a.example", "gone.example"])
        assert res == {"a.example": ["127.0.0.1", "::1"], "gone.example": []}


# ---------------------------------------------------------------------------
# Landing server + browser DNS findings
# ---------------------------------------------------------------------------

import json
import socket

from foci.block import browser_dns_findings, landing_server_listening


class TestLandingServerListening:
    def test_true_when_something_listens(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen()
            assert landing_server_listening(srv.getsockname()[1]) is True

    def test_false_when_nothing_listens(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        assert landing_server_listening(port) is False


class TestBrowserDnsFindings:
    @pytest.fixture
    def home(self, tmp_path, monkeypatch):
        monkeypatch.setattr("foci.block._app_data_roots", lambda: [tmp_path])
        return tmp_path

    def test_chrome_fixed_secure_dns_flagged(self, home):
        state = home / "Google/Chrome/Local State"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"dns_over_https": {"mode": "secure", "templates": "x"}}))
        assert any("Chrome" in f for f in browser_dns_findings())

    def test_chrome_automatic_not_flagged(self, home):
        state = home / "Google/Chrome/Local State"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"dns_over_https": {"mode": "automatic"}}))
        assert browser_dns_findings() == []

    def test_firefox_trr_modes(self, home):
        for name, mode, expect in (("a.default", 3, True), ("b.work", 5, False), ("c.x", 2, True)):
            prof = home / "Firefox/Profiles" / name
            prof.mkdir(parents=True)
            (prof / "prefs.js").write_text(f'user_pref("network.trr.mode", {mode});\n')
        found = browser_dns_findings()
        assert len(found) == 2
        assert any("a.default" in f for f in found) and not any("b.work" in f for f in found)

    def test_missing_or_corrupt_files_ignored(self, home):
        state = home / "Google/Chrome/Local State"
        state.parent.mkdir(parents=True)
        state.write_text("{not json")
        assert browser_dns_findings() == []
