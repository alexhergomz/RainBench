"""Dreams: your own policy inside your own world model. Nothing here touches the game.

    import dreaming, rainworld as rw
    past = list(rw.day(3))[:500]                    # any moment that you lived through
    for step in dreaming.dream(past, ticks=400):    # what your programs believe would come next
        print(step["t"], step["me"]["p"])
"""
import copy
import importlib


def dream(past, ticks=400, step=20, model="world_model", policy="policy"):
    """Yields imagined observations. The policy sees them as if they were real. A body or event that the model says nothing
    about stays as it was; from samples, the first is taken, so repeat the dream for other futures."""
    wm = importlib.import_module(model).WorldModel()
    pi = importlib.import_module(policy).Policy()
    for obs in past:
        wm.observe(obs)
    obs, t = copy.deepcopy(past[-1]), 0
    maps = [o["map"] for o in past if "map" in o and o["room"] == obs["room"]]
    if maps:
        obs["map"] = maps[-1]
    while t < ticks:
        choice = pi.act(obs)
        if choice is None:
            return
        action, n = choice
        n = max(1, min(int(n), step))
        said = (wm.predict([list(action)] * n, [n]) or {})
        said = said.get(n) or said.get(str(n)) or {}
        obs = copy.deepcopy(obs)
        obs.pop("map", None)                 # as in the game: only when it is new
        t += n
        obs["t"] += n
        obs["rain_in"] -= n
        obs["action"] = list(action)
        _move(obs["me"], said.get("me"), n)
        for name, e in obs["entities"].items():
            _move(e, ((said.get("entities") or {}).get(name) or {}).get("p"), n)
        obs["dream"] = said.get("events") or {}
        wm.observe(obs)
        yield obs


def _move(body, said, n):
    if not said:
        return
    p = said if isinstance(said[0], (int, float)) else said[0]
    body["v"] = [(p[0] - body["p"][0]) / n, (p[1] - body["p"][1]) / n]
    body["p"] = list(p)
