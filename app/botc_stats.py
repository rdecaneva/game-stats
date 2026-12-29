"""One player's Blood on the Clocktower record, for the Ravenswood Table app. Pure function over load_matches('botc')."""


def _group(rows: list[tuple[str | None, bool]]) -> list[dict]:
    """[(name, won)] -> [{name, games, wins}], most played first. Rows without a name are left out."""
    counts: dict[str, list[int]] = {}
    for name, won in rows:
        if name:
            c = counts.setdefault(name, [0, 0])
            c[0] += 1
            c[1] += int(won)
    return [{"name": n, "games": g, "wins": w} for n, (g, w) in sorted(counts.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0].casefold()))]


def player_stats(matches: list[dict], player_id: int) -> dict:
    """Totals over every match given (newest first). Games as Storyteller are counted apart: they are neither won nor lost."""
    played, storyteller = [], 0
    for m in matches:
        for p in m["participants"]:
            if p["player_id"] == player_id:
                if p["is_player"]:
                    played.append((m, p))
                else:
                    storyteller += 1
    streak = 0  # +N: the last N games won, -N: lost
    for _, p in played:
        if streak and p["won"] != (streak > 0):
            break
        streak += 1 if p["won"] else -1
    return {
        "games": len(played), "wins": sum(p["won"] for _, p in played), "storyteller": storyteller, "streak": streak,
        "sides": _group([(p["details"].get("alignment"), p["won"]) for _, p in played]),
        "characters": _group([(p["details"].get("character"), p["won"]) for _, p in played]),
        "scripts": _group([(m["details"].get("script_name") or m["details"].get("script"), p["won"]) for m, p in played]),
    }
