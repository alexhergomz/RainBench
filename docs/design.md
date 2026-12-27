# Design

RainBench asks whether a language model can understand a world full of other agents well enough to predict it, act in it, and cope when the situation changes. The model plays Rain World through text and code. It sees no images and its weights are not trained. Whatever it learns has to end up in programs and notes that it writes itself.

## Why Rain World

Technical Minecraft, as used in [PlaythroughBench](https://github.com/luisfsandsilva-star/PlaythroughBench), tests long plans in a world that waits for the player. Recipes are known and machines do what they are told. Rain World is different in most of these respects.

| | Technical modpack | Rain World |
|---|---|---|
| What has to be modelled | recipes, logistics, rates | bodies, and animals that react to you |
| Other agents | mostly obstacles | a food web in which every animal sees, remembers, hunts and flees |
| Best plan | known once the rules are known | depends on what others do and believe |
| Time | waits for you | every day ends with deadly rain |
| Progress | equipment and buildings | karma and knowledge, almost nothing else carries over |

Two properties of the game make it useful for measurement. The first is that each animal keeps track of where it thinks the player is, and it is often wrong. Questions about what an animal intends or believes therefore have exact answers in memory, and nobody has to label anything. The second is that the game is already divided into days and nights. The night is a natural point to fix predictions and improve programs, and the next day tests them.

## Two variants

In the main variant the model is **in the loop**. It is asked for a new program at least every 100 ticks. This tests whether it understands the world while it plays.

In the **program variant** the model writes `policy.py` and `world_model.py`, which then play and predict for a whole day without it. This tests whether the understanding can be put into code that works alone. It exists and is tested, but most of the work so far went into the main variant, and it will be revised. The rest of this page describes the main variant unless it says otherwise.

## Queries

The game stops at least every 100 ticks. Trials with 25, 50, 100 and 200 ticks showed no clear difference in play or prediction, with one run each, and 25 ticks cost 2.5 times as much as 100. The number of queries is the budget of a run.

**Ending early.** A program can call the model back before its ticks are used up, for example when a predator appears. This uses up a query like any other. After a query that ended early, none can end early for the next 200 ticks. Otherwise a model could buy itself faster reactions, and reacting is supposed to be the job of the program.

**Crashes.** A typo says little about how well a model understands the world, so crashes are not punished. The game waits, the model reads the error and sends a repaired program that continues at the same tick. It learns nothing about the new situation in the meantime, and only two crashes within 200 ticks can be repaired, so crashing on purpose is no way around the cooldown. A program that computes for ten seconds without moving the game is stopped and treated like a crash.

**Program bank.** The model can save programs under a name. Policies act, predictors predict, helpers do anything else. All changes are logged, and programs cannot write code themselves.

**Conversations.** At 140,000 tokens the conversation is replaced by a new one. It starts with the model's notebook (up to 40,000 characters), its program bank, the rooms seen so far and the current situation. The limit is the same for all models, whatever their context window.

**Tutorial moves.** People learn how to jump, climb, grab and throw in the first rooms of the game. The runs start after those rooms, so the manual explains these moves ([sdk/loop/moves.md](../sdk/loop/moves.md)). Advanced moves such as slides and wall jumps are left out. This is new in version 3.

**PyTorch.** Since version 3 the model can use PyTorch for its own analysis, and a GPU at night while the game is paused. Memory, time and temperature are limited from outside the sandbox. Programs that play and predict only have numpy.

## What the model may see

The model gets roughly what a human player gets, as JSON: the entities on the current screen with their type, position and speed, the tiles of the screens it has visited, its own body, food, karma, air, and the time until the rain.

Hidden information is used for grading only. This covers the intentions, awareness and beliefs of the animals, everything off screen, the names of rooms behind unused pipes, and the game's internal numbers. The numbers determine the personality of an animal, so the model sees names such as `PinkLizard-2`.

There are some differences to a human player that we accept. The model gets exact numbers, it hears nothing, and an animal on the screen is listed even if a person would hardly notice it in the dark.

## Progress

The reference route has 114 rooms from the first shelter to the room where the slugcat ascends. It follows the direct way described in player guides: Outskirts, Industrial Complex, Chimney Canopy, The Exterior, Five Pebbles, and then down to the Depths. The guides do not mention any glitches on it, but it has not been checked against the rules for glitchless speedruns. Five Pebbles comes first because the end only opens at the highest karma, and he raises the limit.

`completion` is the share of this route that was covered at the closest point to the end. Rooms through which a predator dragged the player do not count.

`score` also considers time. For each room of the route it takes the earliest possible day divided by the day on which the room was reached, or 0 if it was never reached, and averages this over all 114 rooms. The earliest possible day follows from the game's own rules: gates require a certain karma, and each night survived gives one level.

| Rooms | Earliest day |
|---|--:|
| 1 to 10 | 1 |
| 11 to 30 | 3 |
| 31 to 114 | 4 |

A model that keeps trying forever gains very little from it, since every day counts whether it survived or not. The score is a bound and not a realistic pace. Its weak point is that waiting within a day costs nothing except queries.

The karma limit is reported separately, together with milestones such as the first gate, days survived and regions visited.

A bite is not counted as a death. In Rain World a lizard's bite is often survivable, so injuries and deaths are counted separately and only the game decides about death.

## Predictions

On every tick the predictors see everything up to the current tick and the input chosen for the next one. They predict the next 100 ticks:

- the position of the player and of every creature and object in the room
- what each animal intends (`calm`, `hunt_me`, `hunt_other`, `flee`, `other`), whether it is aware of the player, and where it believes the player is
- events such as being hurt, eating or leaving the room

The prediction is stored before the game moves. It costs no query, because the programs make it while they run.

The error is the normalized mean squared error, NMSE. It is 0 for a perfect prediction and 1 for always giving the average. For positions the target is the displacement from now, so predicting that something stays where it is scores about 1. Each species is measured around its own average. Anything a predictor leaves out counts as "does not move", "unknown" or "will not happen". That can be worse than 1.

The time ahead matters. A program that assumes everything keeps its current speed has an error of about 0.2 at one tick, about 1 after half a second and about 3 after 2.5 seconds. The first ticks mostly test momentum. Later ones require knowing what the player and the animals are up to.

All scores have a standard error, calculated by leaving out one day at a time. Forecasts within one chase are strongly related, so treating them as independent would make the errors look much smaller than they are.

## Risk

Before each query the model states what could go wrong, how likely it is to be hurt before the next query, and how likely it is to die that day. These numbers are compared with what happened. A difference is only called a bias if it is more than two standard deviations. The model can see its own record within a run and correct itself. It is not told that models tend to be off in a certain direction, since that would change what is measured.

## Held-out tests

After a run its programs are frozen and tested on recorded situations that are the same for every model.

| Test | What is new |
|---|---|
| `home` | nothing, only other random seeds |
| `rooms` | rooms the model never entered |
| `region` | another region |
| `creatures` | species it never met |
| `body` | another slugcat with different speed and hunger |
| `laws` | changed gravity and running speed |

Which test a recording belongs to depends on what the run has seen, so the number of recordings per test varies and is reported. The `laws` test also helps with contamination: models have read about Rain World, but not about a Rain World with different physics.

The recordings of suite `v1` are in `corpora/v1`. In the program variant the frozen policy additionally plays full days in the live game.

## Nights

At night the model answers questions about the next day, such as whether it will survive or meet a new species. The answers are graded with the Brier score and compared with the frequencies of earlier days. Questions about its own behaviour and about the world are reported separately. For the program variant the world models from before and after the night are both graded on the next day, which shows how much the night was worth.

## Fairness

- The model's programs run in a container without network access, home folder or game files. The only way out is a socket that accepts player inputs.
- Runs have fixed seeds, but the game is not fully repeatable, because rooms load on separate threads. Comparing models properly will need several runs each.
- If the game or the computer crashes, the interrupted day is played again from the morning. Everything the model did on that day is discarded and its queries are refunded. These restarts are counted and reported.
- The model has read about Rain World during training. This cannot be ruled out, only partly measured.
- Baselines matter. A simple script that scores as high as a model is a useful result, because it shows which part of the game needs no understanding.

## Relation to ARC-AGI-3

[ARC-AGI-3](https://arxiv.org/abs/2603.24621) names four abilities: exploration, modelling, setting goals, and planning. RainBench needs the same ones in a world that is not a designed puzzle, where other agents have needs of their own and one life goes on for a long time. ARC-AGI-3 has the advantage that its games are new to the models. For RainBench the closest thing is the `laws` test, and a full run with changed physics would be a natural next step.

## Scores of the program variant

Reports of this variant use a skill score: 1 is perfect, 0 is no better than the best simple rule, and below 0 is worse. For positions the simple rules are "stays where it is" and "keeps its speed", for intentions and events they are the observed frequencies. Forecasts are checked at 4, 20, 40 and 120 ticks ahead. The report also shows how many ticks were played by programs and how many by inputs the model chose one by one.
