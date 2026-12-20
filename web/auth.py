from urllib.parse import urlsplit

NAME = "astrbot_plugin_dot"
PREFIXES = ("/api/v1/plugins/extensions/", "/api/plug/")


def _same_origin(headers, request, dashboard):
    sec_fetch = headers.get("sec-fetch-site")
    if sec_fetch is not None and sec_fetch.lower() != "same-origin":
        return False
    origin = headers.get("origin")
    if not origin:
        return False
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path or parts.query or parts.fragment:
        return False
    forwarded_proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if dashboard.get("ssl", {}).get("enable") or forwarded_proto == "https" or getattr(request, "scheme", None) == "https":
        scheme = "https"
    else:
        scheme = "http"
    hosts = []
    for key in ("host", "x-forwarded-host"):
        val = headers.get(key, "").split(",")[0].strip()
        if val:
            hosts.append(val.lower())
    if origin.lower() in {f"{scheme}://{h}" for h in hosts}:
        return True
    # Reverse proxies that omit X-Forwarded-Proto/Host still preserve browser same-origin fetch metadata
    # and the Dashboard's Bearer Authorization header, which cross-site requests cannot supply.
    if (
        sec_fetch is not None
        and sec_fetch.lower() == "same-origin"
        and headers.get("authorization", "").lower().startswith("bearer ")
    ):
        referer = headers.get("referer")
        if referer:
            ref = urlsplit(referer)
            if f"{ref.scheme}://{ref.netloc}".lower() != origin.lower():
                return False
        return True
    return False


def authorize(request, dashboard, endpoint, write):
    user = getattr(request, "username", None)
    if (not isinstance(user, str) or not user.strip() or user.strip() != user
            or user.lower().startswith("api_key:") or user != dashboard.get("username")
            or getattr(request, "plugin_name", None) != NAME
            or request.path not in {prefix + NAME + "/" + endpoint for prefix in PREFIXES}):
        return 403
    if request.method != ("POST" if write else "GET"):
        return 405
    if write:
        if (request.content_type or "").split(";")[0].strip().lower() != "application/json":
            return 415
        headers = {k.lower(): v for k, v in request.headers.items()}
        if not headers.get("host") or not _same_origin(headers, request, dashboard):
            return 403
    return 200
