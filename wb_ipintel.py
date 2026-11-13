"""Where a proxy exits, and what kind of address that exit is.

The gateway only ever learns an exit's IP address (api.ipify.org, fetched
through the proxy itself). The country and the address kind therefore come from
a public lookup: ip-api.com answers without a key, and `lang=zh-CN` returns the
country name the panel shows.

`hosting` is the signal behind the 住宅 / 机房 split - an address announced by a
hosting provider is treated as a machine room, everything else as residential.
That is a heuristic, not a registry fact, so the announcing network is stored
alongside it and shown to the operator.

A lookup that fails is reported as unknown rather than raised: a proxy that
carries traffic is still usable when the lookup is blocked or rate limited.

Both calls - the echo that names the exit and the geo lookup that describes it
- can be pointed at other services. `WB_EXIT_IP_ENDPOINTS` and
`WB_GEO_ENDPOINTS` take a pipe separated list, and the first entry of each list
is tried first. Without them the single upstream service is used, exactly as
before: a network where api.ipify.org or ip-api.com is unreachable (a mainland
China deployment, for instance) can name the services that do answer there.
"""

import ipaddress
import json
import os
import urllib.parse
import urllib.request

# `message` is requested so a refusal ("private range", "reserved range",
# rate limit) is visible in the payload instead of surfacing as a bare failure.
GEO_ENDPOINT = ("http://ip-api.com/json/%s?lang=zh-CN"
                "&fields=status,message,country,countryCode,isp,org,as,"
                "hosting,proxy,mobile")
LOOKUP_TIMEOUT = 8

# The echo service that names the exit, and the switch that replaces the list.
EXIT_IP_ENDPOINT = "https://api.ipify.org"
EXIT_IP_ENDPOINTS_ENV = "WB_EXIT_IP_ENDPOINTS"

# The geo services that describe the exit, and the switch that replaces the
# list. `{ip}` is replaced with the address being looked up.
GEO_ENDPOINTS_ENV = "WB_GEO_ENDPOINTS"

# Whether a geo service that cannot be reached directly may be retried through
# the exit proxy. Off by default: the lookup is meant to answer about an exit
# without going through that exit.
GEO_VIA_PROXY_ENV = "WB_GEO_VIA_PROXY"

RESIDENTIAL = "residential"
DATACENTER = "datacenter"

TYPE_LABELS = {RESIDENTIAL: "住宅", DATACENTER: "机房"}

# Fields a slot stores about its exit; every one of them may be empty, which
# means "not known" and never "assume something".
FIELDS = ("country", "country_code", "ip_type", "isp", "asn")


def type_label(ip_type):
    """Chinese label for a stored kind, or "" when the kind is unknown."""
    return TYPE_LABELS.get(str(ip_type or "").strip().lower(), "")


def empty():
    """The unknown-exit answer, with the same shape as a successful lookup."""
    return dict.fromkeys(FIELDS, "")


def _split_endpoints(raw):
    """A pipe separated endpoint list; ";" is accepted as well."""
    items = []
    for chunk in str(raw or "").replace(";", "|").split("|"):
        value = chunk.strip()
        if value:
            items.append(value)
    return items


def exit_ip_endpoints():
    """The echo services to ask, in order.

    Without WB_EXIT_IP_ENDPOINTS this is the single upstream service, so an
    installation that never sets it behaves exactly as it did before.
    """
    items = _split_endpoints(os.environ.get(EXIT_IP_ENDPOINTS_ENV))
    return tuple(items) if items else (EXIT_IP_ENDPOINT,)


def geo_endpoints():
    """The geo services to ask, in order.

    Without WB_GEO_ENDPOINTS this is the single upstream service.
    """
    items = _split_endpoints(os.environ.get(GEO_ENDPOINTS_ENV))
    return tuple(items) if items else (GEO_ENDPOINT,)


def geo_via_proxy_enabled():
    """Whether a geo service may be retried through the exit proxy."""
    return str(os.environ.get(GEO_VIA_PROXY_ENV) or "").strip().lower() in (
        "1", "true", "yes", "on")


def is_ip(value):
    """Whether a reply is an IP address rather than a sentence about one."""
    text = str(value or "").strip()
    if not text:
        return False
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _first_text(payload, *keys):
    """The first of `keys` that carries a value, as text."""
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def _format_endpoint(template, address):
    """Fill one endpoint template with the address being looked up."""
    quoted = urllib.parse.quote(address, safe="")
    if "{ip}" in template:
        return template.replace("{ip}", quoted)
    if "%s" in template:
        return template % quoted
    return template


def classify(payload):
    """Turn one ip-api.com reply into the fields a slot stores.

    Anything unusable - a failed status, a missing body, a `hosting` flag that
    is neither true nor false - comes back empty rather than guessed.
    """
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return empty()
    hosting = payload.get("hosting")
    if hosting is True:
        ip_type = DATACENTER
    elif hosting is False:
        ip_type = RESIDENTIAL
    else:
        ip_type = ""
    return {
        "country": str(payload.get("country") or "").strip(),
        "country_code": str(payload.get("countryCode") or "").strip().upper(),
        "ip_type": ip_type,
        "isp": str(payload.get("isp") or payload.get("org") or "").strip(),
        "asn": str(payload.get("as") or "").strip(),
    }


def classify_payload(payload):
    """Turn one geo reply into the fields a slot stores.

    The upstream provider has its own field names; the other services in the
    chain spell the same facts differently, so both are read here. A reply that
    carries none of those facts is unknown rather than guessed.
    """
    if isinstance(payload, dict) and payload.get("status") == "success":
        return classify(payload)
    if not isinstance(payload, dict):
        return empty()
    connection = payload.get("connection")
    if not isinstance(connection, dict):
        connection = {}
    hosting = payload.get("hosting")
    if hosting is None:
        hosting = payload.get("datacenter")
    if hosting is None:
        hosting = payload.get("is_datacenter")
    if hosting is True:
        ip_type = DATACENTER
    elif hosting is False:
        ip_type = RESIDENTIAL
    else:
        ip_type = ""
    return {
        "country": _first_text(payload, "country", "country_name", "countryName"),
        "country_code": _first_text(payload, "country_code", "countryCode",
                                    "country-code").upper(),
        "ip_type": ip_type,
        "isp": _first_text(payload, "isp", "org", "organization",
                           "asn_organization")
               or _first_text(connection, "isp", "org", "organization"),
        "asn": _first_text(payload, "asn", "as")
               or _first_text(connection, "asn", "as"),
    }


def _open(request, timeout):
    """Indirection so tests can answer without a network."""
    return urllib.request.urlopen(request, timeout=timeout)


def fetch_exit_ip(opener, timeout=LOOKUP_TIMEOUT, endpoints=None):
    """The exit address of a proxy, fetched through that proxy.

    Several echo services answer the same question. The first one that answers
    with a valid address wins; a service that is blocked, slow or empty only
    means the next one is tried, so one unreachable endpoint does not hide a
    working exit. The list comes from WB_EXIT_IP_ENDPOINTS; without it the
    single upstream service is used, as before.
    """
    last_error = ""
    for url in (endpoints or exit_ip_endpoints()):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "wb-proxy"})
            open_func = opener.open if opener is not None else _open
            with open_func(request, timeout=timeout) as response:
                value = response.read().decode("utf-8", "replace").strip()
        except Exception as exc:
            last_error = str(exc)[:160]
            continue
        if is_ip(value):
            return value, ""
        last_error = "unexpected reply from %s" % url
    return "", last_error or "no exit ip endpoint answered"


def lookup(ip, timeout=LOOKUP_TIMEOUT, opener=None):
    """Country and address kind for one exit IP; empty fields when unknown.

    The request goes out directly rather than through the proxy being
    described: the lookup has to work even when that proxy only reaches the
    upstream, and it must not be answered by the exit we are asking about.
    When WB_GEO_VIA_PROXY is on, a service that cannot be reached directly is
    retried through the exit proxy - the answer still comes from the geo
    database, not from the exit itself.
    """
    address = str(ip or "").strip()
    if not address:
        return empty()
    for template in geo_endpoints():
        url = _format_endpoint(template, address)
        candidates = [None]
        if opener is not None:
            candidates.append(opener)
        for candidate in candidates:
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "wb-proxy"})
                open_func = candidate.open if candidate is not None else _open
                with open_func(request, timeout=timeout) as response:
                    payload = json.loads(response.read().decode("utf-8", "replace"))
            except Exception:
                continue
            fields = classify_payload(payload)
            if any(str(fields.get(field) or "").strip() for field in FIELDS):
                return fields
    return empty()


def slot_name(country, ip_type):
    """Default slot name: the exit's country and kind, e.g. "美国 住宅".

    No country means no name. "住宅" on its own would not tell two slots apart,
    so the caller is better off falling back to the slot id.
    """
    where = str(country or "").strip()
    if not where:
        return ""
    kind = type_label(ip_type)
    return (where + " " + kind) if kind else where
