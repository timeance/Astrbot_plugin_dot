NAME = "astrbot_plugin_dot"
PREFIXES = ("/api/v1/plugins/extensions/", "/api/plug/")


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
        host = headers.get("host")
        scheme = "https" if dashboard.get("ssl", {}).get("enable") else "http"
        if (not host or headers.get("origin") != f"{scheme}://{host}"
                or headers.get("sec-fetch-site", "same-origin") != "same-origin"):
            return 403
    return 200
