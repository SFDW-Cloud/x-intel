"""Online refresher for bundled `xrev_assets/pv_map.json` and `txid_seed.html`.

Allows anyone cloning X-Intel from GitHub to update GraphQL queryIds and txid SVG seeds
when X.com ships a new frontend build, without storing gigabytes of raw JS bundles.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import re
import urllib.request

from .config import load_config
from .graphql_client import ASSETS_DIR, DEFAULT_UA

ASSET_BASE = "https://abs.twimg.com/x-web/x-web/assets/"
OP_PARAM_RE = re.compile(
    r"params:\{id:`([A-Za-z0-9_-]+)`,metadata:\{[^}]*\},name:`([A-Za-z0-9_]+)`,operationKind:`(query|mutation)`"
)
PV_NAME_RE = re.compile(r"__relay_internal__pv__[A-Za-z0-9_]+")
CHUNK_REF_RE = re.compile(r"(?:\./|assets/)([A-Za-z0-9_.-]+\.js)")


def refresh_bundled_assets(max_rounds: int = 4) -> dict[str, int | bool | str]:
    cfg = load_config()
    proxy = cfg.resolved_proxy()
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        if proxy
        else urllib.request.build_opener()
    )

    req = urllib.request.Request("https://x.com/", headers={"user-agent": DEFAULT_UA})
    html = opener.open(req, timeout=25).read().decode("utf-8", "replace")

    seed_updated = False
    meta_m = re.search(r'<meta[^>]*name="twitter-site-verification"[^>]*>', html)
    svgs_m = re.search(r'<div id="loading-x-anim-svgs">[\s\S]*?</div>', html)
    if meta_m and svgs_m:
        seed_html = (
            f'<!doctype html><html><head><meta charset="utf-8">{meta_m.group(0)}</head>'
            f"<body>{svgs_m.group(0)}</body></html>\n"
        )
        (ASSETS_DIR / "txid_seed.html").write_text(seed_html, encoding="utf-8")
        seed_updated = True

    pv_path = ASSETS_DIR / "pv_map.json"
    pv_map: dict[str, dict] = json.loads(pv_path.read_text(encoding="utf-8")) if pv_path.is_file() else {}

    seen_chunks: set[str] = set()
    to_fetch = set(re.findall(r"abs\.twimg\.com/x-web/x-web/assets/([A-Za-z0-9_.-]+\.js)", html))
    fetched_chunks = 0
    updated_ops = 0

    def _fetch_one(name: str) -> str:
        try:
            r = urllib.request.Request(ASSET_BASE + name, headers={"user-agent": DEFAULT_UA})
            return opener.open(r, timeout=25).read().decode("utf-8", "replace")
        except Exception:
            return ""

    for _ in range(max_rounds):
        batch = sorted(to_fetch - seen_chunks)
        if not batch:
            break
        seen_chunks.update(batch)
        next_wave: set[str] = set()
        with ThreadPoolExecutor(max_workers=10) as pool:
            for name, text in zip(batch, pool.map(_fetch_one, batch)):
                if not text:
                    continue
                fetched_chunks += 1
                for m in OP_PARAM_RE.finditer(text):
                    qid, op_name, kind = m.group(1), m.group(2), m.group(3)
                    pv_block = re.search(r"providedVariables:\{([^}]*)\}", text[m.start() : min(len(text), m.end() + 2500)])
                    if pv_block:
                        pvs = list(dict.fromkeys(PV_NAME_RE.findall(pv_block.group(1))))
                    else:
                        ctx = text[max(0, m.start() - 6000) : min(len(text), m.end() + 2500)]
                        pvs = list(dict.fromkeys(PV_NAME_RE.findall(ctx)))
                    pv_map[op_name] = {"queryId": qid, "kind": kind, "chunk": name, "pv": pvs}
                    updated_ops += 1
                for cm in CHUNK_REF_RE.finditer(text):
                    cand = cm.group(1)
                    if cand not in seen_chunks:
                        next_wave.add(cand)
        to_fetch = next_wave

    pv_path.write_text(json.dumps(pv_map, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "seed_updated": seed_updated,
        "fetched_chunks": fetched_chunks,
        "updated_ops": updated_ops,
        "total_ops": len(pv_map),
    }
