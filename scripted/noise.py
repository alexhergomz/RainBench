"""Baseline: random inputs, each held for a moment."""

import random


class Policy:
    def __init__(self):
        self.rng = random.Random(0)

    def act(self, obs):
        r = self.rng
        return [
            r.choice([-1, -1, 0, 1, 1]),
            r.choice([-1, 0, 0, 1]),
            int(r.random() < 0.3),
            int(r.random() < 0.05),
            int(r.random() < 0.2),
        ], r.randint(4, 30)
