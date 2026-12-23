import base64
import re
import time
import zlib
from pathlib import Path
from urllib.parse import quote, unquote

from planner.pob_code import resolve as resolve_pob_code
from poe2mcp import cdp

NINJA = "https://poe.ninja"
POB_BUILDS_DIR = Path.home() / "Documents" / "Path of Building (PoE2)" / "Builds"
_NINJA_CHAR_RE = re.compile(r"poe\.ninja/poe2/profile/(?P<account>[^/]+)/(?P<league>[^/]+)/character/(?P<name>[^/?#]+)")
_ACCOUNT_CHAR_RE = re.compile(r"^(?P<account>[^/\s]+#\d{3,5})/(?P<name>[^/\s]+)$")


def decode_code(code: str) -> str:
    code = code.strip()
    return zlib.decompress(base64.urlsafe_b64decode(code + "=" * (-len(code) % 4))).decode("utf-8")


def encode_code(xml: str) -> str:
    return base64.urlsafe_b64encode(zlib.compress(xml.encode("utf-8"), 9)).decode("ascii")


def _navigate_and_find(url: str, pattern: str, timeout: float = 20) -> str:
    # Clear old resource entries first: if the tab already shows this page, a stale entry (an older
    # /model/<n> snapshot) would otherwise be returned before the reload finishes.
    cdp.evaluate(NINJA, f"(async () => {{ performance.clearResourceTimings(); location.href = {url!r}; return true }})()",
                 open_url=url)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1)
        try:
            found = cdp.evaluate(NINJA, f"""(() => {{
                if (location.href !== {url!r}) return null;
                const hit = performance.getEntriesByType('resource').map(e => e.name)
                    .filter(n => n.includes({pattern!r})).pop();
                return hit || null }})()""")
        except cdp.BrowserError:
            continue
        if found:
            return found
    raise cdp.BrowserError(f"poe.ninja did not load {pattern} for {url}")


def ninja_characters(account: str) -> list[dict]:
    slug = account.replace("#", "-")
    url = f"{NINJA}/poe2/profile/{quote(slug)}"
    api = _navigate_and_find(url, "/poe2/api/account/characters/")
    data = cdp.fetch_json(NINJA, api.replace(NINJA, ""))
    return [{"name": c["name"], "level": c["level"], "class": c.get("className"), "league": c["league"],
             "league_slug": c["leagueUrl"], "updated": c.get("updated"), "current": c.get("isCurrent"),
             "skills": [s["name"] for s in c.get("skills", [])]} for c in data]


def ninja_character_xml(account_slug: str, league_slug: str, name: str) -> tuple[str, dict]:
    url = f"{NINJA}/poe2/profile/{account_slug}/{league_slug}/character/{name}"
    api = _navigate_and_find(url, f"/characters/{account_slug}/{league_slug}/{name}/model/")
    model = cdp.fetch_json(NINJA, api.replace(NINJA, ""))["charModel"]
    info = {"account": model.get("account"), "name": model.get("name"), "league": model.get("league"),
            "level": model.get("level"), "class": model.get("class"), "updated": model.get("updatedUtc"),
            "source": url}
    return decode_code(model["pathOfBuildingExport"]), info


def load_source(source: str, league_hint: str | None = None) -> tuple[str, dict]:
    """Return (PoB XML, info) from a file path, PoB code, pobb.in link, poe.ninja character URL
    or 'Account#1234/Character'."""
    s = source.strip()
    m = _NINJA_CHAR_RE.search(s)
    if m:
        return ninja_character_xml(m["account"], m["league"], unquote(m["name"]))
    m = _ACCOUNT_CHAR_RE.match(s)
    if m:
        chars = [c for c in ninja_characters(m["account"]) if c["name"].lower() == m["name"].lower()]
        if league_hint:
            chars = [c for c in chars if league_hint.lower() in (c["league"].lower(), c["league_slug"])] or chars
        if not chars:
            raise ValueError(f"{m['name']} not found on poe.ninja for {m['account']}")
        chars.sort(key=lambda c: (not c["current"], c["updated"] or ""), reverse=False)
        c = chars[0]
        return ninja_character_xml(m["account"].replace("#", "-"), c["league_slug"], c["name"])
    p = Path(s)
    if p.suffix.lower() == ".xml" or (len(s) < 260 and p.exists()):
        if not p.exists() and (POB_BUILDS_DIR / s).exists():
            p = POB_BUILDS_DIR / s
        return p.read_text(encoding="utf-8"), {"source": str(p)}
    if s.lstrip().startswith("<"):
        return s, {"source": "xml"}
    return resolve_pob_code(s), {"source": "pob code" if "pobb.in" not in s else s}
