from planner import trade


def parse_fetched(fetched: dict, body: dict, search_id: str | None) -> list[trade.Listing]:
    """Same parsing as planner.trade.search, for results fetched through the browser."""
    listings = []
    for res in fetched.get("result", []):
        if not res:
            continue
        item, listing = res["item"], res["listing"]
        price = listing.get("price") or {}

        def texts(key: str, tag: str = "") -> list[str]:
            return [tag + trade.clean_mod_text(m["description"] if isinstance(m, dict) else m)
                    for m in item.get(key, [])]

        listings.append(trade.Listing(
            id=res["id"], name=item.get("name", ""), base_type=item.get("baseType", ""),
            ilvl=item.get("ilvl"), price_amount=price.get("amount"), price_currency=price.get("currency"),
            rarity=item.get("rarity", "Rare").upper(),
            implicits=texts("enchantMods", "{enchant}") + texts("runeMods", "{enchant}{rune}") + texts("implicitMods"),
            explicits=texts("explicitMods") + texts("craftedMods", "{crafted}") + texts("desecratedMods"),
            corrupted=bool(item.get("corrupted")),
            whisper_account=(listing.get("account") or {}).get("name"),
            stash=(f"{listing['stash'].get('name')} ({listing['stash'].get('x')}, {listing['stash'].get('y')})"
                   if listing.get("stash") else None),
            fee_gold=listing.get("fee"),
            query=body,
            search_id=search_id,
            quality=trade._quality(item),
            sockets=len(item.get("sockets") or []),
            runes=[x.get("typeLine", "") for x in item.get("socketedItems") or []],
            requirements=trade._requirements(item),
        ))
    return listings
