import asyncio
import json
import sys
import time

from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = str(Path(__file__).resolve().parent / "server.py")


async def call(s, name, args):
    t = time.time()
    res = await s.call_tool(name, args)
    text = res.content[0].text
    print(f"{name}: {time.time() - t:.1f}s")
    return json.loads(text)


async def main(source: str):
    params = StdioServerParameters(command=sys.executable, args=[SERVER])
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            ov = await call(s, "load_build", {"source": source})
            print(ov["character"].get("name"), ov["character"]["ascendancy"], ov["damage"]["main_skill"])
            r = await call(s, "rank_passives", {"max_points": 4, "objective": "dps", "limit": 3, "max_candidates": 20})
            for row in r["main_tree"]:
                print(" ", row["name"], row["points"], row["main_dps_pct"], row["ehp_pct"])
            u = await call(s, "find_uniques", {"keywords": "critical", "slot": "Amulet", "limit": 3})
            print(" ", [x["name"] for x in u])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('usage: python poe2mcp/check.py "Account#1234/Character" (or a PoB code / .xml path)')
    asyncio.run(main(sys.argv[1]))
