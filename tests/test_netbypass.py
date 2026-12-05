"""Tests for foci.netbypass — no real DNS."""

from __future__ import annotations

import socket
from unittest.mock import patch

import pytest

from foci import netbypass


@pytest.fixture(autouse=True)
def clean():
    netbypass.uninstall()
    yield
    netbypass.uninstall()


def test_blocked_domain_resolved_via_dns_not_hosts():
    netbypass.install(["youtube.com"])
    with patch.object(netbypass, "_dns_lookup", return_value=["142.250.1.1", "2607:f8b0::1"]):
        res = socket.getaddrinfo("YouTube.com", 443, type=socket.SOCK_STREAM)
    assert [r[4][0] for r in res] == ["142.250.1.1", "2607:f8b0::1"]
    assert res[0][0] == socket.AF_INET and res[1][0] == socket.AF_INET6
    assert res[0][4] == ("142.250.1.1", 443)


def test_family_filter_respected():
    netbypass.install(["youtube.com"])
    with patch.object(netbypass, "_dns_lookup", return_value=["142.250.1.1", "2607:f8b0::1"]):
        res = socket.getaddrinfo("youtube.com", 443, socket.AF_INET)
    assert [r[4][0] for r in res] == ["142.250.1.1"]


def test_other_hosts_untouched():
    netbypass.install(["youtube.com"])
    with patch.object(netbypass, "_dns_lookup") as lookup:
        socket.getaddrinfo("localhost", 80)
    lookup.assert_not_called()


def test_loopback_answers_are_discarded_and_fall_back():
    netbypass.install(["youtube.com"])
    sentinel = [(2, 1, 6, "", ("127.0.0.1", 443))]
    with patch.object(netbypass, "_dns_lookup", return_value=["127.0.0.1"]), \
         patch.object(netbypass, "_original_getaddrinfo", return_value=sentinel) as orig:
        assert socket.getaddrinfo("youtube.com", 443) == sentinel
    orig.assert_called_once()


def test_dns_failure_falls_back_to_system_resolver():
    netbypass.install(["youtube.com"])
    sentinel = [(2, 1, 6, "", ("127.0.0.1", 443))]
    with patch.object(netbypass, "_dns_lookup", side_effect=RuntimeError("down")), \
         patch.object(netbypass, "_original_getaddrinfo", return_value=sentinel):
        assert socket.getaddrinfo("youtube.com", 443) == sentinel


def test_results_are_cached():
    netbypass.install(["youtube.com"])
    with patch.object(netbypass, "_dns_lookup", return_value=["142.250.1.1"]) as lookup:
        socket.getaddrinfo("youtube.com", 443)
        socket.getaddrinfo("youtube.com", 80)
    assert lookup.call_count == 1


def test_uninstall_restores_resolver():
    original = socket.getaddrinfo
    netbypass.install(["youtube.com"])
    assert socket.getaddrinfo is not original
    netbypass.uninstall()
    assert socket.getaddrinfo is netbypass._original_getaddrinfo


def test_empty_list_installs_nothing():
    original = socket.getaddrinfo
    netbypass.install([])
    assert socket.getaddrinfo is original
