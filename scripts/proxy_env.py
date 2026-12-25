"""Настройки подключения для служебных команд Engenio вне окна."""

import os


def proxy_environment() -> dict[str, str]:
    env = dict(os.environ)
    proxy = env.get("ENGENIO_PROXY")
    http_keys = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
    if proxy is not None:
        for key in (*http_keys, "ALL_PROXY", "all_proxy"):
            env.pop(key, None)
        if proxy.strip():
            env.update(dict.fromkeys(http_keys, proxy.strip()))
    entries = ",".join((env.get("NO_PROXY", ""), env.get("no_proxy", ""), "127.0.0.1,localhost,::1"))
    bypass = ",".join(dict.fromkeys(host.strip() for host in entries.split(",") if host.strip()))
    env["NO_PROXY"] = env["no_proxy"] = bypass
    return env
