"""How much of a lizard's mind can be read from the outside?

    python studies/readable.py [steps ahead, default 100]

Compares Opus with trained readers on the same cases. Opus predicted about 100 steps ahead, so only compare it with the
readers at that distance.
"""

import sys, math, pathlib, collections, time, json

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "viz")]
import numpy as np, extract
from concurrent.futures import ProcessPoolExecutor
from rainbench.minds import intent
from rainbench.score import visible, probability
from rainbench import loop

R = ROOT / "runs"
SP = ["GreenLizard", "PinkLizard", "BlueLizard", "WhiteLizard", "YellowLizard"]


def los(m, a, b):
    n = int(max(abs(a[0] - b[0]), abs(a[1] - b[1])) // 10) + 1
    for k in range(n + 1):
        x, y = int((a[0] + (b[0] - a[0]) * k / n) // 20), int((a[1] + (b[1] - a[1]) * k / n) // 20)
        if 0 <= x < m["w"] and 0 <= y < m["h"] and m["tiles"][m["h"] - 1 - y][x] == "#":
            return 0
    return 1


def day(args):
    path, starts, H = args
    rows = extract.rows_so_far(path)
    maps = {}
    out = []
    tr = {}
    room = None
    enter = 0
    want = {i for i in range(0, len(rows) - H, 20)} | set(starts)
    for i, r in enumerate(rows):
        if "_map" in r:
            maps[r["room"]] = r["_map"]
        if r["room"] != room:
            room = r["room"]
            tr = {}
            enter = i
        me = r["me"]["p"]
        m = maps.get(room)
        for e in r["ents"]:
            if e["type"] not in SP or e.get("dead") or not visible(e, r):
                continue
            h = tr.setdefault(e["id"], [])
            d = math.dist(e["p"], me)
            l = h[-1][5] if h and i % 8 and h[-1][5] is not None else (los(m, e["p"], me) if m else 0)
            h.append((i, e["p"][0], e["p"][1], d, math.hypot(*e["v"]), l))
            if i not in want or i + H >= len(rows) or rows[i + H]["room"] != room:
                continue
            t = next((x for x in rows[i + H]["ents"] if x["id"] == e["id"]), None)
            if t is None or t.get("dead") or intent(t, rows[i + H]) is None or intent(e, r) is None:
                continue
            f = [
                SP.index(e["type"]),
                (e["p"][0] - me[0]),
                abs(e["p"][0] - me[0]),
                e["p"][1] - me[1],
                d,
                math.hypot(*e["v"]),
                math.hypot(*r["me"]["v"]),
                i - enter,
                h[0][0] - enter,
                len(h),
                l,
                float(e.get("stun") or 0),
                float(e["id"] in r["me"]["held_by"]),
                r["rain"][0] / r["rain"][1],
                r["me"]["p"][1],
            ]
            b = e.get("body") or [e["p"], e["p"]]
            hd = (b[0][0] - b[-1][0], b[0][1] - b[-1][1])
            f.append(
                ((me[0] - e["p"][0]) * hd[0] + (me[1] - e["p"][1]) * hd[1]) / (d * math.hypot(*hd) + 1e-6)
            )
            for w in (10, 40, 120, 300):
                q = [x for x in h[-w:] if x[0] > i - w]
                f += [
                    q[0][3] - d,
                    sum(x[4] for x in q) / len(q),
                    sum(x[4] < 0.4 for x in q) / len(q),
                    sum(x[5] for x in q) / len(q),
                    min(x[3] for x in q),
                    q[-1][1] - q[0][1],
                ]
            I = intent(e, r)
            J = intent(t, rows[i + H])
            bel = lambda x, mm: math.dist(x["_bel"], mm) / 20 if x.get("_bel") else -1
            hid = [
                float(bool(e.get("_aware"))),
                float(bool(e.get("_sees"))),
                float(bool(e.get("_prey_me"))),
                ["calm", "hunt_me", "hunt_other", "flee", "other"].index(I),
                hash(e["_beh"]) % 1000 if 0 else sum(map(ord, e["_beh"])),
                bel(e, me),
            ]
            out.append(
                (
                    i,
                    e["id"],
                    f,
                    hid,
                    [float(bool(e["_aware"])), float(I == "hunt_me"), float(I == "calm")],
                    [float(bool(t["_aware"])), float(J == "hunt_me"), float(J == "calm")],
                    i in starts,
                )
            )
    return str(path), out


def opus(run):
    names = {int(k): v for k, v in json.loads((run / "state.json").read_text())["names"].items()}
    say = {}
    for c in loop.chunks(run):
        f = c["forecast"] if c["ticks"] and isinstance(c["forecast"], dict) else {}
        for k, v in (f.get("entities") or {}).items() if isinstance(f.get("entities"), dict) else ():
            I = v.get("intent") if isinstance(v, dict) and isinstance(v.get("intent"), dict) else None
            if I is None and not (isinstance(v, dict) and v.get("aware") is not None):
                continue
            s = sum(probability(x) or 0 for x in (I or {}).values()) or 1
            say[c["day"], c["row"], k] = (
                probability(v.get("aware")),
                (probability((I or {}).get("hunt_me")) or 0) / s,
                (probability((I or {}).get("calm")) or 0) / s,
            )
    return names, say


if __name__ == "__main__":
    t0 = time.time()
    H = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    full = R / "full-opus-5-6"
    names, say = opus(full)
    P = [
        p
        for n in (
            "full-opus-5-6",
            "stopped-full-opus-5-6",
            "opus-pilot",
            "len-025",
            "len-050",
            "len-100",
            "len-200",
            "v1-haiku-5-5-learn",
            "v1-haiku-5-5-transfer",
            "v1-opus-5-6-learn",
            "v1-opus-5-6-transfer",
            "v1-sonnet-5-6-learn",
            "v1-sonnet-5-6-transfer",
        )
        for p in sorted((R / n / "truth").glob("*.gz"))
    ]
    jobs = [
        (
            p,
            [r for d, r, _ in say if p.parent.parent.name == "full-opus-5-6" and f"day-{d:03d}." in p.name],
            H,
        )
        for p in P
    ]
    X, HID, NOW, LATER, G, ST = [], [], [], [], [], []
    with ProcessPoolExecutor(4) as ex:
        for g, (path, o) in enumerate(ex.map(day, jobs)):
            fr = path.split("/")[-3]
            dn = int(path.split("day-")[1][:3])
            for i, id_, f, h, a, b, s in o:
                X.append(f)
                HID.append(h)
                NOW.append(a)
                LATER.append(b)
                G.append(g)
                ST.append(say.get((dn, i, names.get(id_))) if fr == "full-opus-5-6" and s else None)
    X, HID, NOW, LATER, G = map(np.array, (X, HID, NOW, LATER, G))
    print("looks", len(X), "days", len(set(G)), f"{time.time() - t0:.0f}s")
    from sklearn.ensemble import HistGradientBoostingRegressor as M
    from sklearn.model_selection import GroupKFold

    def oof(F, y):
        p = np.zeros(len(y))
        for a, b in GroupKFold(8).split(F, y, G):
            p[b] = np.clip(
                M(
                    max_iter=80,
                    learning_rate=0.06,
                    max_leaf_nodes=12,
                    min_samples_leaf=60,
                    l2_regularization=5,
                )
                .fit(F[a], y[a])
                .predict(F[b]),
                0,
                1,
            )
        return p

    op = np.array([s is not None and s[0] is not None for s in ST])
    nm = lambda p, y: ((p - y) ** 2).mean() / y.var()
    print("cases of Opus", op.sum(), collections.Counter(SP[int(x)] for x in X[op, 0]))
    for k, n in enumerate(("aware", "hunt_me", "calm")):
        now = oof(X, NOW[:, k])
        lat = oof(X, LATER[:, k])
        full_ = oof(np.hstack([X, HID]), LATER[:, k])
        o = np.array([s[k] if s and s[0] is not None else 0 for s in ST], float)
        print(
            f"{n:8s} true {LATER[op, k].mean():.2f} | on Opus's cases, 2.5 s ahead: Opus {nm(o[op], LATER[op, k]):.2f}, reader of what is visible {nm(lat[op], LATER[op, k]):.2f}, reader that also knows the hidden state {nm(full_[op], LATER[op, k]):.2f} | reader about NOW {nm(now[op], NOW[op, k]):.2f} | all looks: later {nm(lat, LATER[:, k]):.2f}, hidden {nm(full_, LATER[:, k]):.2f}, now {nm(now, NOW[:, k]):.2f}"
        )
        g = G[op]
        ds = np.unique(g)
        rng = np.random.default_rng(0)
        L = LATER[op, k]
        dif = []
        for _ in range(2000):
            q = np.concatenate([np.flatnonzero(g == d) for d in rng.choice(ds, len(ds))])
            v = L[q].var()
            dif.append((((o[op][q] - L[q]) ** 2).mean() - ((lat[op][q] - L[q]) ** 2).mean()) / v if v else 0)
        print(
            "   Opus minus reader, 90%% range over days: %.2f to %.2f (%d days)"
            % (*np.percentile(dif, [5, 95]), len(ds))
        )

    # other questions, on all samples
    sees, aware, prey = HID[:, 1], HID[:, 0], HID[:, 2]
    bel = HID[:, 5]
    hunt = NOW[:, 1]
    for n, y, m in (
        ("it sees me now", sees, None),
        ("it hunts me now", hunt, None),
        ("it remembers me now", aware, None),
        ("it remembers me but does not see me, now", ((aware == 1) & (sees == 0)).astype(float), None),
        (
            "where it thinks I am is wrong by >3 tiles, among those that remember",
            (bel > 3).astype(float),
            bel >= 0,
        ),
    ):
        i = np.flatnonzero(m) if m is not None else np.arange(len(y))
        p = np.zeros(len(i))
        for a, b in GroupKFold(8).split(X[i], y[i], G[i]):
            p[b] = np.clip(
                M(
                    max_iter=80,
                    learning_rate=0.06,
                    max_leaf_nodes=12,
                    min_samples_leaf=60,
                    l2_regularization=5,
                )
                .fit(X[i][a], y[i][a])
                .predict(X[i][b]),
                0,
                1,
            )
        from sklearn.metrics import roc_auc_score

        dist = X[i, 4] / 20
        print(
            f"{n}: true {y[i].mean():.2f}, reader NMSE {nm(p, y[i]):.2f}, ranks right {roc_auc_score(y[i], p):.0%} | within 15 tiles {nm(p[dist < 15], y[i][dist < 15]):.2f} | n {len(i)}"
        )
    near = X[:, 4] / 20
    from_calm = NOW[:, 1] == 0
    print(
        "hunting changes within 2.5 s: %.0f%% of looks; not hunting -> hunting %.0f%%, hunting -> not %.0f%%"
        % (
            100 * (NOW[:, 1] != LATER[:, 1]).mean(),
            100 * LATER[from_calm, 1].mean(),
            100 * (1 - LATER[~from_calm, 1].mean()),
        )
    )
    mem = (aware == 1) & (sees == 0)
    print(
        "of the looks in which it remembers me, it does not see me in %.0f%%"
        % (100 * mem.sum() / aware.sum())
    )
