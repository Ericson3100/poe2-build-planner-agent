import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# PoB's Lua writes to stdout, which is the MCP channel: keep a copy for MCP and send fd 1 to stderr.
_mcp_stdout = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
os.dup2(2, 1)
sys.stdout = _mcp_stdout

from mcp.server.fastmcp import FastMCP  # noqa: E402

from poe2mcp.session import Planner  # noqa: E402
from poe2mcp import sources  # noqa: E402

mcp = FastMCP("poe2-planner")
P = Planner()


def _out(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


@mcp.tool()
def load_build(source: str, league: str = "") -> str:
    """Load a Path of Exile 2 character or build and measure it with Path of Building.

    Args:
        source: "Account#1234/Character" or a poe.ninja character URL (read through a Chromium browser
            running with --remote-debugging-port=9222), a PoB code, a pobb.in link, an .xml path, or a file name in the PoB Builds folder.
        league: Optional league name when the character exists in several leagues.

    Returns the build overview (same as build_overview).
    """
    return _out(P.load(source, league or None))


@mcp.tool()
def list_characters(account: str) -> str:
    """List an account's PoE2 characters known to poe.ninja (name, level, class, league, last update, skills).

    Args:
        account: Account name with discriminator, e.g. "Account#1234".
    """
    return _out(sources.ninja_characters(account))


@mcp.tool()
def build_overview() -> str:
    """Overview of the loaded build: class, ascendancy, per-skill DPS, defences, attributes vs requirements,
    problems (uncapped resists, unmet requirements, over-reserved spirit), keystones, notables, ascendancy
    nodes, skill groups with supports, and every equipped item with its mods."""
    return _out(P.overview())


@mcp.tool()
def get_stats(pattern: str) -> str:
    """Any Path of Building output stat of the loaded build whose name matches a regex (case-insensitive),
    e.g. "Crit|Speed", "MaximumHitTaken", "Leech", "Bleed". PoB exposes about 750 stats."""
    return _out(P.stats(pattern))


@mcp.tool()
def what_if(items: list[dict] | None = None, add_nodes: list[int] | None = None,
            remove_nodes: list[int] | None = None, disable_groups: list[int] | None = None,
            enable_groups: list[int] | None = None) -> str:
    """Apply changes together and return PoB's measured differences (every damage skill, defences, problems).

    Args:
        items: [{"slot": "Ring 1", "item": ...}] where item is "unique:<name>", "listing:<id>" (from trade_search),
            raw PoB item text, or empty to remove the item. Jewel sockets use slot "Jewel <node id>".
        add_nodes: Passive node ids to allocate; connecting paths are added automatically.
        remove_nodes: Passive node ids to refund; nodes left disconnected are refunded too.
        disable_groups: Skill group numbers (build_overview) to switch off.
        enable_groups: Skill group numbers to switch on.
    """
    return _out(P.what_if({"items": items, "add_nodes": add_nodes, "remove_nodes": remove_nodes,
                           "disable_groups": disable_groups, "enable_groups": enable_groups}))


@mcp.tool()
def search_passives(query: str, max_points: int = 12, limit: int = 25, include_small: bool = False) -> str:
    """Find passive tree notables, keystones, jewel sockets and the build's ascendancy nodes by name or stat
    text, with how many points away each one is from the current tree. Use | or , to search several terms,
    e.g. "critical|bleed|attack speed". include_small adds small nodes.
    """
    return _out(P.search_nodes(query, max_points, limit, include_small))


@mcp.tool()
def pob_config(set_values: dict | None = None, find: str = "") -> str:
    """Read the build's Path of Building configuration, or change it and re-measure the baseline.

    Conditional effects (on kill, while moving, enemy is bleeding, charges, boss type...) only count when the
    matching config input is on, so heralds or "killed recently" nodes may measure as 0 until enabled.

    Args:
        set_values: {"inputName": value} with booleans, numbers or strings (PoB input names, e.g.
            "conditionKilledRecently": true, "enemyIsBoss": "Pinnacle"); null removes an input.
        find: Regex to list available PoB inputs (name, type, label), e.g. "killed|herald|charges".
    Returns the current inputs and, when changed, how the baseline stats moved.
    """
    out = P.config(set_values)
    if find:
        out["available"] = _config_options(find)
    return _out(out)


def _config_options(pattern: str) -> list[dict]:
    import re
    from poe2mcp.session import ROOT
    path = ROOT / "vendor" / "PathOfBuilding-PoE2" / "src" / "Modules" / "ConfigOptions.lua"
    rx = re.compile(pattern, re.I)
    out = []
    for m in re.finditer(r'\{\s*var = "(?P<var>[^"]+)",\s*type = "(?P<type>[^"]+)",\s*label = "(?P<label>[^"]*)"(?P<rest>[^\n]*)',
                         path.read_text(encoding="utf-8")):
        if rx.search(m["var"]) or rx.search(m["label"]):
            lst = re.search(r"list = \{(.*?)\}\s*,", m["rest"])
            out.append({"name": m["var"], "type": m["type"], "label": re.sub(r"\^(x[0-9A-Fa-f]{6}|\d)", "", m["label"]),
                        **({"values": re.findall(r'val = "([^"]+)"', lst.group(1))} if lst else {})})
    return out[:40]


@mcp.tool()
def rank_passives(max_points: int = 6, objective: str = "balanced", limit: int = 10,
                  include_small: bool = False, max_candidates: int = 90) -> str:
    """Measure every reachable notable, keystone and jewel socket within max_points (path included) and rank
    them by gain per point; also measures unallocated ascendancy nodes. About 0.6 s per candidate.

    Args:
        max_points: Longest path to consider.
        objective: "dps", "ehp" or "balanced" (dps% + ehp%). New problems are penalised.
        limit: Rows to return.
        include_small: Also rank small and attribute nodes.
        max_candidates: Cap on evaluations (closest first).
    """
    return _out(P.rank_passives(max_points, objective, limit, include_small, max_candidates))


@mcp.tool()
def refund_candidates(objective: str = "balanced", limit: int = 12) -> str:
    """Allocated notables and keystones ranked by how little the build loses per point if refunded (with the
    path nodes that only served them). Use it to find points to move during a respec."""
    return _out(P.refund_candidates(objective, limit))


@mcp.tool()
def find_uniques(keywords: str = "", slot: str = "", max_level: int = -1, limit: int = 25) -> str:
    """Search Path of Building's unique item database (current game data) by name, base, mod text or mod tags.

    Args:
        keywords: Terms separated by | (any of them); join words with & to require all, e.g.
            "critical & attack|bleed". Tags such as "critical", "attack", "physical", "life" also match.
        slot: Optional equipment slot to filter (e.g. "Ring 1", "Body Armour", "Weapon 1", "Jewel").
        max_level: Highest level requirement; -1 uses the character's level.
        limit: Rows to return.
    Returns name, base, level, mod lines (with roll ranges) and tags. Explain how each unique works from its mods.
    """
    return _out(P.find_uniques(keywords, slot, None if max_level < 0 else max_level, limit))


@mcp.tool()
def rank_uniques(slot: str, keywords: str = "", names: list[str] | None = None, objective: str = "balanced",
                 limit: int = 10, max_candidates: int = 40) -> str:
    """Equip candidate uniques in a slot one at a time and rank them by measured gain (mid rolls), with
    poe.ninja price in exalted orbs.

    Args:
        slot: Slot to test, e.g. "Amulet", "Ring 2", "Weapon 1", "Jewel 7960".
        keywords: Filter candidates like find_uniques (ignored when names is given).
        names: Exact unique names to test.
        objective: "dps", "ehp" or "balanced".
    """
    return _out(P.rank_uniques(slot, keywords, names, objective, limit, max_candidates))


@mcp.tool()
def trade_stat_ids(text: str, kind: str = "explicit") -> str:
    """Find official trade-site stat ids whose text contains `text`. kind: explicit, implicit, rune, enchant,
    pseudo, desecrated."""
    from planner import trade
    return _out([{"id": sid, "text": t} for sid, t in trade.find_stats(text, kind)[:20]])


@mcp.tool()
def trade_search(slot: str, stats: list[dict] | None = None, max_price_exalted: float = -1, category: str = "",
                 name: str = "", base_type: str = "", via: str = "api", limit: int = 10) -> str:
    """Search the official PoE2 trade site and return the cheapest listings (price converted to exalted).

    Searches are rate limited (about 3 per 5 s and 15 per minute): combine requirements into one search.

    Args:
        slot: Slot the item is for (used only for bookkeeping and level filter).
        stats: [{"id": "explicit.stat_...", "min": 30, "max": null}] from trade_stat_ids.
        max_price_exalted: Highest price; -1 for no limit.
        category: Trade category, e.g. accessory.ring, armour.boots, weapon.onesword, jewel.
        name: Exact unique name. base_type: Exact base type.
        via: "api" (direct) or "browser" (through the logged-in browser on port 9222; same limits).
    Returns listing ids for what_if / evaluate_listings and a search URL to open on the site.
    """
    return _out(P.trade_search(slot, stats or [], None if max_price_exalted < 0 else max_price_exalted,
                               category, name, base_type, via, limit))


@mcp.tool()
def evaluate_listings(listing_ids: list[str], slot: str, objective: str = "balanced") -> str:
    """Equip trade listings (from trade_search) one at a time in a slot and rank them by measured gain and gain
    per exalted."""
    return _out(P.evaluate_listings(listing_ids, slot, objective))


@mcp.tool()
def prices(names: list[str]) -> str:
    """Current poe.ninja prices in exalted orbs for uniques, currency, runes, soul cores, gems."""
    out = {}
    for n in names:
        p = P.prices.get(n)
        out[n] = None if p is None else round(P.prices.to_exalted(p.divine), 2)
    return _out(out)


@mcp.tool()
def spirit_report() -> str:
    """Skill groups that reserve spirit, how much each reserves, and what the build loses if each is turned off."""
    return _out(P.spirit_report())


@mcp.tool()
def compare_build(source: str) -> str:
    """Compare the loaded build with a reference build (same source formats as load_build, e.g. a top
    player's poe.ninja character or a guide's pobb.in): key stats side by side, passives only in each,
    gems only in each, and items per slot with the reference item's mods."""
    return _out(P.compare(source))


@mcp.tool()
def export_build(name: str, items: list[dict] | None = None, add_nodes: list[int] | None = None,
                 remove_nodes: list[int] | None = None, disable_groups: list[int] | None = None,
                 enable_groups: list[int] | None = None) -> str:
    """Apply changes (same arguments as what_if) and save the result into the user's Path of Building Builds
    folder, so it appears in the PoB app; also returns the PoB import code."""
    return _out(P.export({"items": items, "add_nodes": add_nodes, "remove_nodes": remove_nodes,
                          "disable_groups": disable_groups, "enable_groups": enable_groups}, name))


@mcp.tool()
def tree_changes_image(add_nodes: list[int] | None = None, remove_nodes: list[int] | None = None,
                       title: str = "", out_path: str = "") -> str:
    """Draw the loaded build's passive tree as a PNG with nodes to allocate circled in green and nodes to
    refund in red (connecting paths are expanded like what_if). Useful to show a respec plan.

    Args:
        add_nodes: Passive node ids to allocate.
        remove_nodes: Passive node ids to refund.
        title: Text at the top of the image; also used as the file name.
        out_path: Optional PNG path; defaults to .cache/images/<title>.png in the repository.
    Returns the image path and the names of the allocated and refunded nodes.
    """
    return _out(P.tree_image(add_nodes or [], remove_nodes or [], title, out_path))


def main():
    mcp.run()


if __name__ == "__main__":
    main()
