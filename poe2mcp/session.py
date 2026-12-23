import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from planner import itemdata, trade
from planner.analysis import requirement_violations
from planner.pob_engine import (Engine, apply_item, damage_skills, diff_stats, with_main_skill, with_nodes,
                                with_skills_enabled)
from planner.pob_xml import load_build, parse_item_text
from planner.prices import PriceBook
from planner.tree import DATA_DIR as TREE_DIR, load_tree
from poe2mcp import cdp, sources
from poe2mcp.trade_ext import parse_fetched

ROOT = Path(__file__).resolve().parent.parent
POB_TREE_DIR = ROOT / "vendor" / "PathOfBuilding-PoE2" / "src" / "TreeData"
KEY_STATS = [
    "BuildDPS", "MainDPS", "TotalEHP", "Life", "EnergyShield", "Mana", "Spirit", "SpiritUnreserved",
    "FireResist", "ColdResist", "LightningResist", "ChaosResist", "Armour", "Evasion", "DeflectionRating",
    "BlockChance", "PhysicalMaximumHitTaken", "FireMaximumHitTaken", "ColdMaximumHitTaken",
    "LightningMaximumHitTaken", "ChaosMaximumHitTaken", "CritChance", "CritMultiplier", "Speed",
    "HitChance", "Str", "Dex", "Int", "MovementSpeedMod", "LifeRegenRecovery", "LifeLeechGainRate",
]
DEFENCE_STATS = [
    "Life", "EnergyShield", "Mana", "TotalEHP", "Armour", "Evasion", "DeflectionRating", "BlockChance",
    "FireResist", "ColdResist", "LightningResist", "ChaosResist", "PhysicalMaximumHitTaken",
    "FireMaximumHitTaken", "ColdMaximumHitTaken", "LightningMaximumHitTaken", "ChaosMaximumHitTaken",
    "LifeRegenRecovery", "LifeLeechGainRate", "MovementSpeedMod", "Spirit", "SpiritUnreserved",
]
OFFENCE_STATS = ["CritChance", "CritMultiplier", "Speed", "HitChance", "AverageHit", "WithBleedDPS",
                 "BleedChance", "TotalDPS", "CombinedDPS"]
UNIQUE_KINDS = {
    "Helmet": ["helmet"], "Body Armour": ["body"], "Gloves": ["gloves"], "Boots": ["boots"], "Belt": ["belt"],
    "Amulet": ["amulet"], "Ring 1": ["ring"], "Ring 2": ["ring"], "Ring 3": ["ring"],
    "Flask 1": ["flask"], "Flask 2": ["flask"],
    "Charm 1": ["flask"], "Charm 2": ["flask"], "Charm 3": ["flask"],
}
WEAPON_KINDS = ["axe", "bow", "claw", "crossbow", "dagger", "flail", "mace", "sceptre", "spear", "staff",
                "sword", "talisman", "wand", "focus", "shield", "quiver", "traptool"]
_TAG_RE = re.compile(r"\{[^}]*\}")


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _clean_mod(line: str) -> str:
    return _TAG_RE.sub("", line).strip()


_RANGE_TAG = re.compile(r"\{range:([\d.]+)\}")
_ROLL = re.compile(r"\((-?[\d.]+)-(-?[\d.]+)\)")


def resolved_mods(raw: str) -> list[str]:
    """Mod lines of a PoB item with roll ranges replaced by the item's actual values."""
    lines = [ln.strip() for ln in raw.strip().splitlines() if ln.strip()]
    start = next((i for i, ln in enumerate(lines) if ln.startswith("Implicits:")), None)
    if start is None:
        return []
    out = []
    for ln in lines[start + 1:]:
        m = _RANGE_TAG.search(ln)
        r = float(m.group(1)) if m else 0.5

        def roll(x):
            lo, hi = float(x.group(1)), float(x.group(2))
            v = lo + (hi - lo) * r
            return str(int(round(v))) if lo.is_integer() and hi.is_integer() else f"{v:.1f}"

        text = _ROLL.sub(roll, _TAG_RE.sub("", ln)).strip()
        if text and text != "Corrupted":
            out.append(text)
    return out


def _round(v):
    return round(v, 1) if isinstance(v, float) else v


def _ensure_tree(version: str) -> None:
    target = TREE_DIR / f"tree_{version}.json"
    if not target.exists():
        src = POB_TREE_DIR / version / "tree.json"
        if not src.exists():
            raise FileNotFoundError(f"PoB has no passive tree {version}; update vendor/PathOfBuilding-PoE2")
        target.write_bytes(src.read_bytes())


@dataclass
class Planner:
    engine: Engine | None = None
    xml: str | None = None
    info: dict = field(default_factory=dict)
    build: object = None
    base: dict = field(default_factory=dict)
    skills: list[dict] = field(default_factory=list)
    main_group: int = 0
    main_active: int = 1
    listings: dict = field(default_factory=dict)
    _cache: dict = field(default_factory=dict)
    _prices: PriceBook | None = None

    # ── loading ───────────────────────────────────────────────────────────────

    def _engine(self) -> Engine:
        if self.engine is None:
            self.engine = Engine()
        return self.engine

    def load(self, source: str, league: str | None = None) -> dict:
        xml, info = sources.load_source(source, league)
        build = load_build(io.StringIO(xml))
        _ensure_tree(build.tree_version)
        self.xml, self.info, self.build = xml, info, build
        self.listings, self._cache = {}, {}
        self.info["league"] = info.get("league") or league or build.league or self.current_league()
        self._prices = None
        eng = self._engine()
        self.skills = damage_skills(eng, xml)
        top = max(self.skills, key=lambda s: s["dps"]) if self.skills else None
        if top:
            self.main_group, self.main_active = top["group"], top["active"]
        self.base = self.measure(xml, full=True)
        return self.overview()

    def _need(self):
        if self.xml is None:
            raise RuntimeError("No build loaded. Call load_build first.")

    @staticmethod
    def current_league() -> str:
        data = trade.request_json(f"{trade.BASE}/data/leagues", ttl=86400)
        leagues = [lg["id"] for lg in data["result"] if lg.get("realm") == "poe2"]
        return next((lg for lg in leagues if "Hardcore" not in lg and not lg.startswith("HC ")
                     and lg != "Standard"), "Standard")

    @property
    def prices(self) -> PriceBook:
        if self._prices is None:
            self._prices = PriceBook(self.info["league"])
        return self._prices

    # ── measuring ─────────────────────────────────────────────────────────────

    def measure(self, xml: str, full: bool = True) -> dict:
        """Stats of a build XML. full=True adds every damage skill's DPS (one PoB run per skill)."""
        key = (_hash(xml), full)
        if key in self._cache:
            return self._cache[key]
        eng = self._engine()
        main_xml = with_main_skill(xml, self.main_group, self.main_active) if self.main_group else xml
        stats = dict(eng.evaluate_xml(main_xml))
        stats["MainDPS"] = stats.get("CombinedDPS", 0) or 0
        per_skill = {}
        if full and self.skills:
            root = ET.fromstring(xml)
            sk = root.find("Skills")
            groups = sk.find(f"SkillSet[@id='{sk.get('activeSkillSet', '1')}']").findall("Skill")
            for s in self.skills:
                if s["group"] <= len(groups) and groups[s["group"] - 1].get("enabled") == "false":
                    per_skill[s["skill"]] = {"dps": 0.0, "crit": 0.0}
                    continue
                if (s["group"], s["active"]) == (self.main_group, self.main_active):
                    st = stats
                else:
                    st = eng.evaluate_xml(with_main_skill(xml, s["group"], s["active"]))
                per_skill[s["skill"]] = {"dps": st.get("CombinedDPS", 0) or 0, "crit": st.get("CritChance", 0) or 0}
            stats["BuildDPS"] = sum(v["dps"] for v in per_skill.values())
        else:
            stats["BuildDPS"] = stats["MainDPS"]
        stats["_skills"] = per_skill
        self._cache[key] = stats
        return stats

    def delta(self, xml: str, full: bool = True) -> dict:
        base = self.base if full else self.measure(self.xml, full=False)
        after = self.measure(xml, full=full)
        changes = {k: {"before": _round(a), "after": _round(b), "change": _round(d)}
                   for k, (a, b, d) in diff_stats(base, after, KEY_STATS).items() if abs(d) > 1e-6}
        before_v = set(requirement_violations(base))
        after_v = requirement_violations(after)
        out = {"changes": changes,
               "new_problems": [v for v in after_v if v not in before_v],
               "fixed_problems": [v for v in before_v if v not in after_v]}
        for name, key in (("main_dps_pct", "MainDPS"), ("build_dps_pct", "BuildDPS"), ("ehp_pct", "TotalEHP")):
            if base.get(key):
                out[name] = round(100 * (after.get(key, 0) - base[key]) / base[key], 2)
        if full and after["_skills"]:
            out["skills"] = {k: {"dps_before": round(base["_skills"].get(k, {}).get("dps", 0)),
                                 "dps_after": round(v["dps"])} for k, v in after["_skills"].items()}
        return out

    @staticmethod
    def score(result: dict, objective: str) -> float:
        dps = result.get("main_dps_pct", 0.0)
        ehp = result.get("ehp_pct", 0.0)
        penalty = 50 * len(result.get("new_problems", []))
        if objective == "dps":
            return dps - penalty
        if objective in ("ehp", "defence", "defense"):
            return ehp - penalty
        return dps + ehp - penalty

    # ── changes ───────────────────────────────────────────────────────────────

    def item_text(self, spec: str) -> str:
        """`unique:<name>`, `listing:<id>`, or raw PoB item text."""
        s = spec.strip()
        if s.lower().startswith("unique:"):
            name = s.split(":", 1)[1].strip()
            u = itemdata.uniques().get(name) or next(
                (v for k, v in itemdata.uniques().items() if k.lower() == name.lower()), None)
            if u is None:
                raise ValueError(f"Unknown unique '{name}'")
            return u.item_text()
        if s.lower().startswith("listing:"):
            lid = s.split(":", 1)[1].strip()
            if lid not in self.listings:
                raise ValueError(f"Unknown listing {lid}; run trade_search first")
            return self.listings[lid]["listing"].to_pob_text()
        parse_item_text(0, s)
        return s

    def expand_nodes(self, add: list[int], remove: list[int]) -> tuple[list[int], list[int]]:
        tree = load_tree(self.build.tree_version)
        allocated = set(self.build.nodes) - set(remove)
        full_add: list[int] = []
        for node in add:
            for n in tree.path_to(allocated | set(full_add), node):
                if n not in full_add:
                    full_add.append(n)
        before = self._reachable(set(self.build.nodes) | set(full_add))
        after = self._reachable(set(self.build.nodes) | set(full_add) - set(remove))
        full_remove = list(dict.fromkeys(list(remove) + sorted(before - after - set(remove))))
        return full_add, full_remove

    def _reachable(self, nodes: set[int]) -> set[int]:
        """Main-tree nodes connected to the class start. Nodes the tree file cannot connect (for example
        ascendancy-granted ones) are left out, so a refund never drags them along."""
        tree = load_tree(self.build.tree_version)
        starts = [n for n in nodes if n in tree.class_start]
        seen, queue = set(starts), list(starts)
        while queue:
            n = queue.pop()
            for o in tree.adjacent.get(n, ()):
                if o in nodes and o not in seen and o not in tree.ascendancy:
                    seen.add(o)
                    queue.append(o)
        return seen

    def apply(self, changes: dict) -> tuple[str, dict]:
        xml = self.xml
        notes = {}
        toggles = {g: False for g in changes.get("disable_groups") or []}
        toggles.update({g: True for g in changes.get("enable_groups") or []})
        if toggles:
            xml = with_skills_enabled(xml, toggles)
        for it in changes.get("items") or []:
            xml = apply_item(xml, it["slot"], self.item_text(it["item"]) if it.get("item") else None)
        if changes.get("add_nodes") or changes.get("remove_nodes"):
            add, rem = self.expand_nodes(changes.get("add_nodes") or [], changes.get("remove_nodes") or [])
            xml = with_nodes(xml, set(add), set(rem))
            tree = load_tree(self.build.tree_version)
            notes = {"allocated": [tree.nodes[n].name for n in add if n in tree.nodes],
                     "refunded": [tree.nodes[n].name for n in rem if n in tree.nodes],
                     "points_spent": len(add), "points_refunded": len(rem)}
        return xml, notes

    def what_if(self, changes: dict) -> dict:
        self._need()
        xml, notes = self.apply(changes)
        return {**self.delta(xml), **({"tree": notes} if notes else {})}

    # ── overview ──────────────────────────────────────────────────────────────

    def overview(self) -> dict:
        self._need()
        b, st = self.build, self.base
        tree = load_tree(b.tree_version)
        nodes = [tree.nodes[n] for n in b.nodes if n in tree.nodes]
        groups = []
        for i, g in enumerate(b.skills, 1):
            if g.granted_by and not any(not x.is_support for x in g.gems):
                continue
            groups.append({"group": i, "enabled": g.enabled, "slot": g.slot, "granted_by": g.granted_by,
                           "gems": [f"{x.name} {x.level}/{x.quality}" + ("" if x.enabled else " (off)")
                                    for x in g.gems]})
        raw = {int(el.get("id")): el.text or "" for el in ET.fromstring(self.xml).find("Items").findall("Item")}
        items = {}
        for slot, item_id in sorted(b.slots.items()):
            it = b.items.get(item_id)
            if it is None:
                continue
            items[slot] = {"name": it.name if it.name != it.base else None, "base": it.base, "rarity": it.rarity,
                           "mods": resolved_mods(raw.get(item_id, "")), "runes": it.runes,
                           "corrupted": it.corrupted}
        for node_id, item_id in sorted(b.jewel_sockets.items()):
            it = b.items.get(item_id)
            if it:
                items[f"Jewel {node_id}"] = {"name": it.name, "base": it.base, "rarity": it.rarity,
                                             "mods": resolved_mods(raw.get(item_id, ""))}
        main = max(st["_skills"].items(), key=lambda kv: kv[1]["dps"])[0] if st["_skills"] else None
        return {
            "character": {**{k: v for k, v in self.info.items() if k != "source"}, "class": b.class_name,
                          "ascendancy": b.ascendancy, "level": b.level, "tree_version": b.tree_version,
                          "source": self.info.get("source")},
            "damage": {"main_skill": main,
                       "skills": {k: {"dps": round(v["dps"]), "crit_chance": round(v["crit"], 1)}
                                  for k, v in st["_skills"].items()},
                       **{k: _round(st.get(k)) for k in OFFENCE_STATS if st.get(k) is not None}},
            "defence": {k: _round(st.get(k)) for k in DEFENCE_STATS if st.get(k) is not None},
            "attributes": {a: {"have": _round(st.get(a)), "required": _round(st.get(f"Req{a}"))}
                           for a in ("Str", "Dex", "Int")},
            "problems": requirement_violations(st),
            "passives": {
                "allocated": len(b.nodes),
                "keystones": [{"name": n.name, "stats": list(n.stats)} for n in nodes if n.kind == "keystone"],
                "notables": [n.name for n in nodes if n.kind == "notable"],
                "ascendancy": [n.name for n in nodes if n.kind == "ascendancy" and n.stats],
                "weapon_set_nodes": {k: [tree.nodes[n].name for n in v if n in tree.nodes
                                         and tree.nodes[n].kind in ("notable", "keystone")]
                                     for k, v in b.weapon_set_nodes.items()},
                "jewel_sockets": [n.id for n in nodes if n.kind == "jewel"],
            },
            "skill_groups": groups,
            "items": items,
        }

    def config(self, set_values: dict | None = None) -> dict:
        """Read or change PoB's configuration inputs (conditions such as "enemy killed recently")."""
        self._need()
        root = ET.fromstring(self.xml)
        cfg = root.find("Config")
        cset = cfg.find(f"ConfigSet[@id='{cfg.get('activeConfigSet', '1')}']") if cfg is not None else None
        if cset is None:
            cset = cfg if cfg is not None else ET.SubElement(root, "Config")
        if set_values:
            for name, value in set_values.items():
                el = cset.find(f"Input[@name='{name}']")
                if value is None:
                    if el is not None:
                        cset.remove(el)
                    continue
                if el is None:
                    el = ET.SubElement(cset, "Input", name=name)
                for attr in ("boolean", "number", "string"):
                    el.attrib.pop(attr, None)
                if isinstance(value, bool):
                    el.set("boolean", "true" if value else "false")
                elif isinstance(value, (int, float)):
                    el.set("number", str(value))
                else:
                    el.set("string", str(value))
            before = self.base
            self.xml = ET.tostring(root, encoding="unicode")
            self._cache = {}
            self.base = self.measure(self.xml, full=True)
            changes = {k: {"before": _round(a), "after": _round(b)}
                       for k, (a, b, d) in diff_stats(before, self.base, KEY_STATS).items() if abs(d) > 1e-6}
        else:
            changes = None
        current = {}
        for el in cset.findall("Input"):
            current[el.get("name")] = (el.get("boolean") == "true" if el.get("boolean") is not None
                                       else float(el.get("number")) if el.get("number") is not None
                                       else el.get("string"))
        return {"config": current, **({"baseline_changes": changes} if changes is not None else {})}

    def stats(self, pattern: str) -> dict:
        self._need()
        rx = re.compile(pattern, re.I)
        return {k: _round(v) for k, v in sorted(self.base.items()) if not k.startswith("_") and rx.search(k)}

    # ── passive tree ──────────────────────────────────────────────────────────

    def _distances(self, max_points: int) -> dict[int, tuple[int, list[int]]]:
        tree = load_tree(self.build.tree_version)
        alloc = {n for n in self.build.nodes if tree.ascendancy.get(n) is None}
        parent: dict[int, int | None] = {n: None for n in alloc}
        dist = {n: 0 for n in alloc}
        q = deque(alloc)
        while q:
            n = q.popleft()
            if dist[n] >= max_points:
                continue
            for o in tree.adjacent.get(n, ()):
                if o in dist or tree.ascendancy.get(o) is not None or o in tree.class_start:
                    continue
                dist[o], parent[o] = dist[n] + 1, n
                q.append(o)
        out = {}
        for n, d in dist.items():
            if d == 0:
                continue
            path, cur = [], n
            while cur is not None and cur not in alloc:
                path.append(cur)
                cur = parent[cur]
            out[n] = (d, list(reversed(path)))
        return out

    def search_nodes(self, query: str, max_points: int = 12, limit: int = 25,
                     include_small: bool = False) -> list[dict]:
        self._need()
        tree = load_tree(self.build.tree_version)
        words = [w for w in re.split(r"\s*\|\s*|\s*,\s*", query.lower()) if w]
        dist = self._distances(max_points)
        out = []
        for n in tree.nodes.values():
            if n.kind not in ("notable", "keystone", "jewel", "ascendancy") + (("small",) if include_small else ()):
                continue
            if tree.ascendancy.get(n.id) not in (None, self.build.ascendancy):
                continue
            text = (n.name + " " + " ".join(n.stats)).lower()
            if not any(w in text for w in words):
                continue
            allocated = n.id in self.build.nodes
            if not allocated and n.id not in dist and tree.ascendancy.get(n.id) is None:
                continue
            out.append({"id": n.id, "name": n.name, "kind": n.kind, "stats": list(n.stats),
                        "allocated": allocated,
                        "points_away": 0 if allocated else (dist[n.id][0] if n.id in dist else None)})
        out.sort(key=lambda r: (r["allocated"], r["points_away"] if r["points_away"] is not None else 99,
                                r["kind"] == "small"))
        return out[:limit]

    def rank_passives(self, max_points: int = 6, objective: str = "balanced", limit: int = 10,
                      include_small: bool = False, max_candidates: int = 90) -> dict:
        """Measure every reachable notable/keystone/jewel socket (with its path) and rank by gain per point."""
        self._need()
        tree = load_tree(self.build.tree_version)
        kinds = {"notable", "keystone", "jewel"} | ({"small", "attribute"} if include_small else set())
        dist = self._distances(max_points)
        cands = sorted(((d, n, p) for n, (d, p) in dist.items() if tree.nodes[n].kind in kinds),
                       key=lambda x: x[0])[:max_candidates]
        rows = []
        for d, n, path in cands:
            r = self.delta(with_nodes(self.xml, set(path), set()), full=False)
            rows.append({"node_id": n, "name": tree.nodes[n].name, "kind": tree.nodes[n].kind,
                         "stats": list(tree.nodes[n].stats), "points": d,
                         "path": [tree.nodes[x].name for x in path[:-1]],
                         "main_dps_pct": r.get("main_dps_pct", 0), "ehp_pct": r.get("ehp_pct", 0),
                         "new_problems": r["new_problems"], "fixed_problems": r["fixed_problems"],
                         "score_per_point": round(self.score(r, objective) / d, 3)})
        rows.sort(key=lambda r: r["score_per_point"], reverse=True)
        no_effect = sum(1 for r in rows if not r["main_dps_pct"] and not r["ehp_pct"])
        asc = []
        if self.build.ascendancy:
            for n, name in tree.ascendancy.items():
                node = tree.nodes.get(n)
                if (name != self.build.ascendancy or n in self.build.nodes or node is None
                        or node.kind != "ascendancy" or not node.stats):
                    continue
                add, _ = self.expand_nodes([n], [])
                if not add or len(add) > 4:
                    continue
                r = self.delta(with_nodes(self.xml, set(add), set()), full=False)
                asc.append({"node_id": n, "name": node.name, "stats": list(node.stats), "points": len(add),
                            "main_dps_pct": r.get("main_dps_pct", 0), "ehp_pct": r.get("ehp_pct", 0),
                            "new_problems": r["new_problems"]})
            asc.sort(key=lambda r: self.score(r, objective), reverse=True)
        return {"objective": objective, "evaluated": len(cands), "reachable": len(dist),
                "measured_no_effect": no_effect, "main_tree": rows[:limit],
                "ascendancy_not_allocated": asc[:8],
                "note": "Measured on the main skill only; confirm the picks with what_if (all skills). "
                        "Keystones and on-hit/conditional effects can be undervalued if PoB's config "
                        "does not enable the condition."}

    def refund_candidates(self, objective: str = "balanced", limit: int = 12) -> dict:
        """Allocated notables/keystones whose removal (with nodes left disconnected) costs the least."""
        self._need()
        tree = load_tree(self.build.tree_version)
        rows = []
        for n in self.build.nodes:
            node = tree.nodes.get(n)
            if node is None or node.kind not in ("notable", "keystone") or tree.ascendancy.get(n):
                continue
            _, rem = self.expand_nodes([], [n])
            r = self.delta(with_nodes(self.xml, set(), set(rem)), full=False)
            sets = [k for k, v in self.build.weapon_set_nodes.items() if n in v]
            rows.append({"node_id": n, "name": node.name, "kind": node.kind, "stats": list(node.stats),
                         **({"weapon_sets": sets} if sets else {}),
                         "points_freed": len(rem), "main_dps_pct": r.get("main_dps_pct", 0),
                         "ehp_pct": r.get("ehp_pct", 0), "new_problems": r["new_problems"],
                         "loss_per_point": round(-self.score(r, objective) / max(1, len(rem)), 3)})
        rows.sort(key=lambda r: r["loss_per_point"])
        return {"objective": objective, "cheapest_to_refund": rows[:limit],
                "note": "Points freed include path nodes that only connected this notable. weapon_sets marks "
                        "nodes bought with weapon-set points (they only free those). PoB does not flag "
                        "keystones that enable gear (e.g. wielding a two-hander in one hand) or effects it "
                        "cannot measure (stun, ailment avoidance): judge those before recommending a refund."}

    # ── uniques ───────────────────────────────────────────────────────────────

    def _slot_kinds(self, slot: str) -> list[str]:
        if slot in UNIQUE_KINDS:
            return UNIQUE_KINDS[slot]
        if slot.startswith("Jewel"):
            return ["jewel"]
        if slot.startswith("Weapon"):
            it = self.build.equipped().get(slot) if self.build else None
            base = itemdata.bases().get(it.base) if it else None
            t = (base.type if base else "").lower()
            match = [k for k in WEAPON_KINDS if k in t.replace("one handed ", "").replace("two handed ", "")]
            return match or WEAPON_KINDS
        return []

    def find_uniques(self, keywords: str = "", slot: str = "", max_level: int | None = None,
                     limit: int = 25) -> list[dict]:
        """Search PoB's unique database. keywords: words or phrases separated by | (any) or & (all);
        matched against name, base, mod text and mod tags."""
        kinds = self._slot_kinds(slot) if slot else None
        level = max_level if max_level is not None else (self.build.level if self.build else None)
        any_terms = [t.strip().lower() for t in keywords.split("|") if t.strip()]
        out = []
        for u in itemdata.uniques().values():
            if kinds and u.kind not in kinds:
                continue
            if level is not None and u.level > level:
                continue
            raw = u.text.lower()
            if any_terms and not any(all(p.strip() in raw for p in t.split("&")) for t in any_terms):
                continue
            lines = u.text.splitlines()[2:]
            mods = [_clean_mod(ln) for ln in lines
                    if ln.strip() and not re.match(r"^(League|Requires|Implicits|Variant|Selected Variant|"
                                                   r"Source|Has Alt Variant|LevelReq|Sockets|Rune)\b", ln)]
            tags = sorted({t for ln in lines for m in re.findall(r"\{tags:([^}]*)\}", ln) for t in m.split(",")})
            out.append({"name": u.name, "base": u.base, "kind": u.kind, "level": u.level, "mods": mods,
                        "tags": tags})
        out.sort(key=lambda r: r["name"])
        return out[:limit]

    def rank_uniques(self, slot: str, keywords: str = "", names: list[str] | None = None,
                     objective: str = "balanced", limit: int = 10, max_candidates: int = 40) -> dict:
        self._need()
        if names:
            cands = [{"name": n} for n in names]
        else:
            cands = self.find_uniques(keywords, slot, limit=max_candidates)
        rows = []
        for c in cands[:max_candidates]:
            try:
                xml = apply_item(self.xml, slot, self.item_text(f"unique:{c['name']}"))
                r = self.delta(xml, full=False)
            except Exception as e:
                rows.append({"name": c["name"], "error": str(e)[:200]})
                continue
            price = self.prices.get(c["name"])
            rows.append({"name": c["name"], "main_dps_pct": r.get("main_dps_pct", 0), "ehp_pct": r.get("ehp_pct", 0),
                         "changes": {k: v["change"] for k, v in r["changes"].items()},
                         "new_problems": r["new_problems"], "fixed_problems": r["fixed_problems"],
                         "price_exalted": round(self.prices.to_exalted(price.divine), 1) if price else None,
                         "score": round(self.score(r, objective), 2)})
        rows.sort(key=lambda r: r.get("score", -1e9), reverse=True)
        current = self.build.equipped().get(slot)
        return {"slot": slot, "current": f"{current.name} ({current.base})" if current else None,
                "objective": objective, "ranked": rows[:limit],
                "note": "Uniques measured at mid rolls, latest variant; conditional mods depend on PoB config."}

    # ── trade ─────────────────────────────────────────────────────────────────

    def trade_search(self, slot: str, stats: list[dict], max_price_exalted: float | None = None,
                     category: str = "", name: str = "", base_type: str = "", via: str = "api",
                     limit: int = 10) -> dict:
        self._need()
        body = trade.build_query(
            name=name or None, base_type=base_type or None, category=category or None,
            stats=[trade.StatFilter(s["id"], min=s.get("min"), max=s.get("max")) for s in stats],
            max_price=max_price_exalted, max_level=self.build.level)
        league = self.info["league"]
        if via == "browser":
            origin = "https://www.pathofexile.com"
            from urllib.parse import quote
            found = cdp.fetch_json(origin, f"/api/trade2/search/poe2/{quote(league)}", body=body,
                                   open_url=f"{origin}/trade2/search/poe2/{quote(league)}")
            ids = found.get("result", [])[:min(limit, 10)]
            fetched = (cdp.fetch_json(origin, f"/api/trade2/fetch/{','.join(ids)}?query={found['id']}")
                       if ids else {"result": []})
            total, listings = found.get("total", 0), parse_fetched(fetched, body, found.get("id"))
            rate = found.get("_rate_limit", {})
        else:
            total, listings = trade.search(league, body, limit=limit)
            rate = {}
        rows = []
        for lst in listings:
            price = (self.prices.listing_in_exalted(lst.price_amount, lst.price_currency)
                     if lst.price_amount is not None else None)
            self.listings[lst.id] = {"listing": lst, "price": price}
            rows.append({"listing_id": lst.id, "item": f"{lst.name} {lst.base_type}".strip(),
                         "price": f"{lst.price_amount} {lst.price_currency}", "price_exalted": price and round(price, 1),
                         "mods": lst.mods, "seller": lst.whisper_account, "level_req": lst.requirements.get("Level")})
        rows.sort(key=lambda r: r["price_exalted"] if r["price_exalted"] is not None else 1e9)
        return {"total": total, "listings": rows, "search_url": trade.search_link(league, body),
                **({"rate_limit": rate} if rate else {})}

    def evaluate_listings(self, listing_ids: list[str], slot: str, objective: str = "balanced") -> list[dict]:
        self._need()
        out = []
        for lid in listing_ids:
            r = self.delta(apply_item(self.xml, slot, self.item_text(f"listing:{lid}")))
            price = self.listings[lid]["price"]
            out.append({"listing_id": lid, "price_exalted": price and round(price, 1), **r,
                        "score": round(self.score(r, objective), 2),
                        "score_per_exalted": round(self.score(r, objective) / price, 3) if price else None})
        out.sort(key=lambda r: r["score"], reverse=True)
        return out

    # ── spirit, compare, export ───────────────────────────────────────────────

    def spirit_report(self) -> list[dict]:
        self._need()
        root = ET.fromstring(self.xml)
        sk = root.find("Skills")
        groups = sk.find(f"SkillSet[@id='{sk.get('activeSkillSet', '1')}']").findall("Skill")
        free = self.base.get("SpiritUnreserved", 0)
        out = []
        for idx, grp in enumerate(groups, 1):
            if grp.get("enabled") == "false":
                continue
            r = self.delta(with_skills_enabled(self.xml, {idx: False}))
            reserved = r["changes"].get("SpiritUnreserved", {}).get("change", 0)
            if reserved <= 0:
                continue
            out.append({"group": idx, "skills": [g.get("nameSpec") for g in grp.findall("Gem")],
                        "spirit_reserved": round(reserved), "build_dps_pct_if_off": r.get("build_dps_pct", 0),
                        "ehp_pct_if_off": r.get("ehp_pct", 0),
                        "other_changes_if_off": {k: v["change"] for k, v in r["changes"].items()
                                                 if k not in ("SpiritUnreserved",)}})
        return out

    def compare(self, source: str) -> dict:
        self._need()
        xml, info = sources.load_source(source)
        other = load_build(io.StringIO(xml))
        _ensure_tree(other.tree_version)
        tree = load_tree(self.build.tree_version)
        mine, theirs = set(self.build.nodes), set(other.nodes)

        def named(ids, kinds=("notable", "keystone", "ascendancy", "jewel")):
            return [{"id": n, "name": tree.nodes[n].name, "kind": tree.nodes[n].kind}
                    for n in sorted(ids) if n in tree.nodes and tree.nodes[n].kind in kinds]

        eng = self._engine()
        st = dict(eng.evaluate_xml(xml))
        gem = lambda b: {g.name for grp in b.skills for g in grp.gems if not grp.granted_by}
        items = {}
        for slot in sorted(set(self.build.equipped()) | set(other.equipped())):
            a, c = self.build.equipped().get(slot), other.equipped().get(slot)
            items[slot] = {"mine": a and (a.name if a.rarity == "UNIQUE" else f"{a.rarity} {a.base}"),
                           "theirs": c and (c.name if c.rarity == "UNIQUE" else f"{c.rarity} {c.base}"),
                           "theirs_mods": [m.text for m in c.implicits + c.explicits] if c else []}
        return {"reference": {**info, "class": other.class_name, "ascendancy": other.ascendancy,
                              "level": other.level},
                "stats": {k: {"mine": _round(self.base.get(k)), "theirs": _round(st.get(k))}
                          for k in ["CombinedDPS", "TotalEHP", "Life", "EnergyShield", "Armour", "Evasion",
                                    "CritChance", "CritMultiplier", "Speed", "ChaosResist", "Spirit"]},
                "passives_only_theirs": named(theirs - mine), "passives_only_mine": named(mine - theirs),
                "gems_only_theirs": sorted(gem(other) - gem(self.build)),
                "gems_only_mine": sorted(gem(self.build) - gem(other)),
                "items": items}

    def tree_image(self, add_nodes: list[int], remove_nodes: list[int], title: str = "",
                   out_path: str = "") -> dict:
        """PNG of the passive tree with the given changes marked (paths expanded like what_if)."""
        from poe2mcp import tree_image
        self._need()
        add, rem = self.expand_nodes(add_nodes or [], remove_nodes or [])
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", title or "tree_changes")[:60]
        path = Path(out_path) if out_path else ROOT / ".cache" / "images" / f"{name}.png"
        tree_image.render(TREE_DIR / f"tree_{self.build.tree_version}.json", set(self.build.nodes), add, rem,
                          path, title, labelled=set(add_nodes or []) | set(remove_nodes or []))
        tree = load_tree(self.build.tree_version)
        return {"path": str(path),
                "allocated": [tree.nodes[n].name for n in add if n in tree.nodes],
                "refunded": [tree.nodes[n].name for n in rem if n in tree.nodes]}

    def export(self, changes: dict, name: str) -> dict:
        self._need()
        xml, notes = self.apply(changes or {})
        path = sources.POB_BUILDS_DIR / f"{re.sub(r'[^A-Za-z0-9 _.-]', '_', name)}.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(xml, encoding="utf-8")
        return {"path": str(path), "pob_code": sources.encode_code(xml), **({"tree": notes} if notes else {})}
