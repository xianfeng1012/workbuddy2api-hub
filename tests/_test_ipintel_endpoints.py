"""Where the exit is named and described: the echo chain and the geo chain.

Two third-party services decide what a proxy slot knows about itself: an echo
service names the exit address, a geo service describes it. A mainland China
deployment often cannot reach either of them, and a single unreachable service
used to mean "this proxy has no exit" even when the proxy was carrying traffic
perfectly well.

So both calls now walk a list of services: the first one that answers wins, and
a service that is blocked only means the next one is tried. Both lists are
opt-in - without WB_EXIT_IP_ENDPOINTS / WB_GEO_ENDPOINTS the single upstream
service is used, exactly as before, and WB_GEO_VIA_PROXY stays off, so the
lookup keeps describing an exit without going through that exit.

No network access: every service is stubbed.
"""

import json
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import wb_ipintel as I

PASS = FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] " + label)
    else:
        FAIL += 1
        print("  [FAIL] " + label + ("  " + str(extra) if extra else ""))


class FakeResponse(object):
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener(object):
    """An opener that answers from a per-URL table and records what it saw."""

    def __init__(self, table, default_error=None):
        self.table = dict(table)
        self.default_error = default_error
        self.urls = []

    def open(self, request, timeout=None):
        url = request.full_url
        self.urls.append(url)
        answer = self.table.get(url, self.default_error)
        if callable(answer):
            answer = answer(url)
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            raise OSError("blocked")
        if isinstance(answer, bytes):
            return FakeResponse(answer)
        return FakeResponse(str(answer).encode("utf-8"))


print("[1] without the switches, the upstream services are the only ones asked")

with mock.patch.dict(os.environ, {}, clear=False):
    os.environ.pop("WB_EXIT_IP_ENDPOINTS", None)
    os.environ.pop("WB_GEO_ENDPOINTS", None)
    os.environ.pop("WB_GEO_VIA_PROXY", None)
    check("the exit echo is the upstream one",
          I.exit_ip_endpoints() == ("https://api.ipify.org",), I.exit_ip_endpoints())
    check("the geo service is the upstream one",
          I.geo_endpoints() == (I.GEO_ENDPOINT,), I.geo_endpoints())
    check("the lookup does not go through the exit by default",
          I.geo_via_proxy_enabled() is False)

print()
print("[2] the switches replace the lists")

with mock.patch.dict(os.environ, {
        "WB_EXIT_IP_ENDPOINTS": "https://a.example/ip | https://b.example/ip",
        "WB_GEO_ENDPOINTS": "https://geo-a.example/{ip};https://geo-b.example/{ip}",
        "WB_GEO_VIA_PROXY": "1",
}):
    check("the exit list is split on both separators, in order",
          I.exit_ip_endpoints() == ("https://a.example/ip", "https://b.example/ip"),
          I.exit_ip_endpoints())
    check("the geo list is split too",
          I.geo_endpoints() == ("https://geo-a.example/{ip}",
                                "https://geo-b.example/{ip}"),
          I.geo_endpoints())
    check("the proxy switch reads as on", I.geo_via_proxy_enabled() is True)

for value in ("true", "yes", "on", "TRUE", " 1 "):
    with mock.patch.dict(os.environ, {"WB_GEO_VIA_PROXY": value}):
        check("the proxy switch accepts %r" % value,
              I.geo_via_proxy_enabled() is True)

for value in ("0", "", "false", "no", "off"):
    with mock.patch.dict(os.environ, {"WB_GEO_VIA_PROXY": value}):
        check("the proxy switch reads %r as off" % value,
              I.geo_via_proxy_enabled() is False)

with mock.patch.dict(os.environ, {"WB_EXIT_IP_ENDPOINTS": "   "}):
    check("an empty list falls back to the upstream service",
          I.exit_ip_endpoints() == ("https://api.ipify.org",), I.exit_ip_endpoints())

print()
print("[3] the exit echo walks the list until one answers with an address")

opener = FakeOpener({
    "https://a.example/ip": OSError("blocked"),
    "https://b.example/ip": "1.2.3.4",
})
ip, error = I.fetch_exit_ip(opener, timeout=5,
                            endpoints=("https://a.example/ip",
                                       "https://b.example/ip"))
check("a blocked service is skipped", ip == "1.2.3.4", (ip, error))
check("both services were tried", len(opener.urls) == 2, opener.urls)
check("and no error is reported when one answered", error == "", error)

opener = FakeOpener({"https://a.example/ip": "not an address",
                     "https://b.example/ip": "5.6.7.8"})
ip, error = I.fetch_exit_ip(opener, timeout=5,
                            endpoints=("https://a.example/ip",
                                       "https://b.example/ip"))
check("a reply that is not an address is skipped", ip == "5.6.7.8", (ip, error))
check("and a working exit reports no error", error == "", error)

opener = FakeOpener({"https://a.example/ip": "not an address"})
ip, error = I.fetch_exit_ip(opener, timeout=5,
                            endpoints=("https://a.example/ip",))
check("a list where nothing answers reports no exit", ip == "", (ip, error))
check("and names the service that misbehaved", "a.example" in error, error)

opener = FakeOpener({"https://a.example/ip": "1.2.3.4"})
ip, _ = I.fetch_exit_ip(opener, timeout=7, endpoints=("https://a.example/ip",))
check("the opener is the one that carries the request",
      opener.urls == ["https://a.example/ip"], opener.urls)

print()
print("[4] the geo lookup walks the list too, and reads other services' fields")

generic = json.dumps({
    "country": "中国", "country_code": "cn",
    "connection": {"isp": "China Telecom", "asn": "AS4134"},
}).encode("utf-8")

with mock.patch.dict(os.environ, {"WB_GEO_ENDPOINTS": "https://geo.example/{ip}"}):
    with mock.patch.object(I, "_open", lambda request, timeout: FakeResponse(generic)):
        found = I.lookup("1.2.3.4")
check("a service with other field names still fills the country",
      found["country"] == "中国", found)
check("and the country code", found["country_code"] == "CN", found)
check("and the network that announces the address",
      found["isp"] == "China Telecom", found)
check("and its asn", found["asn"] == "AS4134", found)
check("but claims no kind when the service does not say", found["ip_type"] == "", found)

asked = []


def recording_open(request, timeout):
    asked.append(request.full_url)
    return FakeResponse(generic)


with mock.patch.dict(os.environ, {"WB_GEO_ENDPOINTS": "https://geo.example/{ip}"}):
    with mock.patch.object(I, "_open", recording_open):
        I.lookup("1.2.3.4")
check("the service is asked about that address",
      asked and "1.2.3.4" in asked[0], asked)
check("an %s template is filled as well",
      "1.2.3.4" in I._format_endpoint("https://geo.example/%s", "1.2.3.4"),
      I._format_endpoint("https://geo.example/%s", "1.2.3.4"))

tried = []


def counting_open(request, timeout):
    tried.append(request.full_url)
    if len(tried) == 1:
        raise OSError("blocked")
    return FakeResponse(generic)


with mock.patch.dict(os.environ, {"WB_GEO_ENDPOINTS": "https://geo-a.example/{ip}|https://geo-b.example/{ip}"}):
    with mock.patch.object(I, "_open", counting_open):
        found = I.lookup("1.2.3.4")
check("a geo service that cannot be reached is skipped",
      found["country"] == "中国", found)
check("and the next one is asked", len(tried) == 2, tried)

print()
print("[5] the lookup may be retried through the exit, only when asked")

blocked = {"count": 0}


def blocked_then_proxy(request, timeout):
    blocked["count"] += 1
    raise OSError("geo blocked")


proxy_opener = FakeOpener({"https://geo.example/1.2.3.4": generic})

with mock.patch.dict(os.environ, {"WB_GEO_ENDPOINTS": "https://geo.example/{ip}"}):
    with mock.patch.object(I, "_open", blocked_then_proxy):
        found = I.lookup("1.2.3.4")
check("without the switch the exit is not used", found == I.empty(), found)
check("and the blocked service was the only one tried",
      blocked["count"] == 1, blocked)

blocked["count"] = 0
with mock.patch.dict(os.environ, {"WB_GEO_ENDPOINTS": "https://geo.example/{ip}",
                                   "WB_GEO_VIA_PROXY": "1"}):
    with mock.patch.object(I, "_open", blocked_then_proxy):
        found = I.lookup("1.2.3.4", opener=proxy_opener)
check("with the switch the exit answers for the blocked service",
      found["country"] == "中国", found)
check("and the request went through the exit",
      proxy_opener.urls == ["https://geo.example/1.2.3.4"], proxy_opener.urls)

print()
print("[6] only an address counts as an exit")

check("an address is an address", I.is_ip("1.2.3.4") is True)
check("an ipv6 address too", I.is_ip("2001:db8::1") is True)
check("a sentence is not", I.is_ip("1.2.3.4\nsome words") is False)
check("a page of html is not", I.is_ip("<html></html>") is False)
check("nothing is not", I.is_ip("") is False)
check("nor is a number without dots", I.is_ip("12345") is False)

print()
print("PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
