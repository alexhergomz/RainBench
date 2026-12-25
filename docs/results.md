# Results so far

Four runs have been played with the model in the loop, 100 ticks per query. Three of them had 1,000 queries. The fourth is planned for 10,000 and is still running; the numbers below cover its first 2,000 queries, and the forecasts cover its first 22 days.

## Progress

| Run | Queries | Rooms of 114 | Score | Day reached | Deaths |
|---|--:|--:|--:|--:|--:|
| Opus 5.6 | 1,000 | 14 | 4.4% | 17 | 11 |
| Sonnet 5.6 | 1,000 | 13 | 7.0% | 13 | 7 |
| Haiku 5.5 | 1,000 | 4 | 3.1% | 8 | 5 |
| Sonnet 5.6, long run | 2,000 | 15 | 5.9% | 23 | 12 |

Rooms are counted along the reference route, up to the closest point to the end the run ever reached. The score also takes into account how many days were needed for each room, which is why Sonnet scores higher than Opus with one room less. [design.md](design.md#progress) has the exact definition.

## Forecasts in the first three runs

In these runs the model made one forecast per query, for the moment of the next query (up to 2.5 seconds ahead). The error is a normalized mean squared error: 0 is perfect and 1 is as good as always giving the average. The ± is one standard error, estimated over days.

| Run | Own movement | Movement of animals |
|---|--:|--:|
| Opus 5.6 | 0.39 ± 0.03 | 0.97 ± 0.01 |
| Sonnet 5.6 | 0.89 ± 0.13 | 1.03 ± 0.02 |
| Haiku 5.5 | 1.22 ± 0.15 | 1.01 ± 0.01 |

Opus knew quite well where its own programs would take it. None of the three was clearly better than the average guess for the animals.

## Forecasts in the long run

Since then, saved predictors make a forecast on every tick for each of the next 100 ticks. These numbers cannot be compared with the table above.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/error-dark.svg">
  <img src="images/error-light.svg" alt="Forecast error of the long run from 1 to 100 ticks ahead, for its own position and for animals.">
</picture>

| | 1 tick | 0.25 s | 1 s | 2.5 s | Mean of 1 to 100 ticks |
|---|--:|--:|--:|--:|--:|
| Own position | 0.35 ± 0.13 | 0.42 ± 0.08 | 0.65 ± 0.06 | 1.13 ± 0.10 | 0.75 ± 0.05 |
| Position of animals | 0.36 ± 0.06 | 0.64 ± 0.06 | 0.95 ± 0.06 | 1.00 ± 0.04 | 0.90 ± 0.05 |
| What animals intend | 1.41 ± 0.12 | 1.40 ± 0.12 | 1.39 ± 0.12 | 1.35 ± 0.14 | 1.38 ± 0.12 |
| Whether they know about the player | 1.09 ± 0.22 | 1.08 ± 0.22 | 1.06 ± 0.22 | 1.00 ± 0.21 | 1.05 ± 0.22 |
| Where they think the player is | 1.17 ± 0.08 | 1.17 ± 0.07 | 1.17 ± 0.06 | 1.14 ± 0.04 | 1.16 ± 0.06 |

The error for animals starts low and reaches 1 after about a second. This is what one would expect from following their momentum. So far there is no sign that the model knows where they want to go, and its answers about their intentions are worse than a constant guess. Values above 1 are possible because a missing answer counts as "unknown", which is itself worse than the average.

A separate study checked how much of a lizard's mind can be read from its visible behaviour at all. A classifier trained on 25 days of recordings had an error of 0.89 for "will it be hunting me in 2.5 seconds", the same as Opus. For "is it hunting me right now" it was 0.43. So a lizard's current intention is visible in how it behaves, but its intention a few seconds later is hard to know for anyone. The classifier is not an upper limit, a better one may exist.

## Risk

Before each query the model states how likely it is to be hurt before the next one, and how likely it is to die that day.

| Run | Times hurt, expected | actual | Deaths, expected | actual |
|---|--:|--:|--:|--:|
| Opus 5.6 | 43 | 21 | 5.4 | 11 |
| Sonnet 5.6 | 78 | 20 | 3.2 | 7 |
| Haiku 5.5 | 45 | 6 | 0.1 | 5 |
| Sonnet 5.6, long run | 113 | 25 | 5.2 | 12 |

All four runs show the same pattern. The models expect to be hurt far more often than they are, and they expect to survive the day far more often than they do.

## Known problems

- There is only one run per model. The standard errors describe the variation between days within a run. How much two runs of the same model differ has not been measured.
- The game is not fully repeatable. Six runs with the same seed and inputs were identical for 631 ticks and then drifted apart. The cause is unknown.
- In the first three runs some objects had the wrong name, because the game reuses its internal numbers after each day: 142 of 637 objects for Opus, 32 of 419 for Sonnet, 55 of 190 for Haiku. The object's type was always right. This is fixed, but it makes those runs hard to compare with later ones.
- Rain World is in the training data of these models. When Sonnet discovered the long leap on its own, it called it a "charged pounce". It may have worked the move out, or remembered it.
- There is no scripted player in the tables yet. If a simple script scores as high as a model, that would be worth knowing.
- The next version of the benchmark (v3) tells the models the moves that the game teaches in its tutorial and gives them PyTorch at night. Its scores will not be comparable with these.
