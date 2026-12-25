"""Check the mod in the real game. Takes about a minute.

    python -m tests.live

Covers scenes, creature minds, changed physics, sleep, the next cycle, and another slugcat in another region.
"""

import collections
import time

from rainbench import game

STILL, UP = (0, 0, 0, 0, 0), (0, 1, 0, 0, 0)  # a scene starts on all fours, up makes the slugcat stand
failed = []


def check(name, good, detail=""):
    print("ok  " if good else "FAIL", name, detail, flush=True)
    if not good:
        failed.append(name)


def jump(g):
    """Height of a jump from rest, in units."""
    rows = g.step(UP, 20)["rows"] + g.step(STILL, 20)["rows"]
    start = rows[-1]["me"]["p"][1]
    up = g.step((0, 0, 1, 0, 0), 12)["rows"] + g.step(STILL, 60)["rows"]
    return max(r["me"]["p"][1] for r in up) - start


def main():
    t0 = time.time()
    with game.Game() as g:
        g.start(seed=1, den="SU_S01")
        for kind in ("PinkLizard", "Scavenger", "BigSpider"):
            r = g.scene(
                room="SU_A22",
                seed=3,
                timer_left=9000,
                creatures="clear",
                spawn=f"{kind}:1",
                items="fruit:2,rock:1",
                food=2,
            )
            rows = r["rows"] + g.step((1, 0, 0, 0, 0), 120)["rows"]
            first, mine = rows[0], [e for row in rows for e in row["ents"] if e["type"] == kind]
            check(
                f"scene with {kind}",
                first["room"] == "SU_A22"
                and first["me"]["food"] == 2
                and "_map" in first
                and len(mine) > 20
                and any("_bel" in e for e in mine),
                f"{collections.Counter(e.get('_beh') for e in mine).most_common(3)} aware {sum(bool(e.get('_aware')) for e in mine)}/{len(mine)} "
                f"belief {sum('_bel' in e for e in mine)} items {sorted({e['type'] for e in first['ents']})} end {rows and r['end']}",
            )
        heights = {}
        jump(g)  # the first scene after others differs slightly
        for law in ({}, {"gravity": 0.6}, {"run": 1.5}, {}):
            g.law(**law)
            g.scene(room="SU_A22", seed=5, timer_left=9000, creatures="clear")
            high = jump(g)
            g.scene(room="SU_A22", seed=5, timer_left=9000, creatures="clear")
            a = g.step(UP, 20)["rows"][-1]["me"]["p"][0]
            b = g.step((1, 0, 0, 0, 0), 30)["rows"][-1]["me"]["p"][0]
            heights[str(law) + str(len(heights))] = (round(high), round(b - a))
        base, light, fast, again = heights.values()
        check("less gravity jumps higher", light[0] > base[0] * 1.2, str(heights))
        check("faster legs run further", fast[1] > base[1] * 1.15)
        check("laws can be restored", abs(again[0] - base[0]) <= 8 and abs(again[1] - base[1]) <= 12)
        g.scene(room="SU_S01", food=5, seed=1, timer_left=9000)
        end, n = None, 0
        while end is None and n < 3000:
            r = g.step(STILL, 100)
            end, n = r["end"], n + len(r["rows"])
        check("sleeps when fed and still", end == "sleep", f"end {end} after {n} ticks, {r.get('progress')}")
        if end:
            r = g.wake()
            row, p = r["rows"][0], g.progress()
            check(
                "the next cycle begins",
                row["me"]["alive"] and row["me"]["karma"] == 1 and p["cycle"] == 1 and p["survives"] == 1,
                f"room {row['room']} food {row['me']['food']} karma {row['me']['karma']} cycle {p['cycle']} survives {p['survives']}",
            )
            for n in (1, 2, 3, 7):  # the end has to be reported for any step length
                g.scene(room="SU_S01", food=5, seed=1, timer_left=9000)
                end = None
                for _ in range(3000 // n):
                    end = g.step(STILL, n)["end"]
                    if end:
                        break
                check(f"sleep is told in steps of {n}", end == "sleep", str(end))
                g.wake()
        r = g.start(slugcat="Red", den="HI_S01", seed=2)
        me = r["rows"][0]["me"]
        check(
            "another slugcat in another region",
            r["rows"][0]["room"] == "HI_S01" and me["food_need"] == 6,
            f"{r['rows'][0]['room']} needs {me['food_need']}",
        )
    print(f"{len(failed)} failed, {time.time() - t0:.0f} s, guard {g.guard.stats}")


if __name__ == "__main__":
    main()
