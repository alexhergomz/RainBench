# RainBench

A benchmark in which language models play [Rain World](https://store.steampowered.com/app/312520/Rain_World/) by writing programs. It is part of [Play by Code](https://github.com/Minerva-Laboratories/play-by-code), a family of benchmarks with one game each.

![A slugcat on a pole leaps over a vulture that swoops at it, lands and runs away](docs/images/vulture.webp)

*Day 16 of a long run by Claude Sonnet 5.6. The program was waiting for the green lizard to walk under the pole when a vulture came down.*

Rain World is full of animals that have their own business. They eat, sleep, hunt, run away and remember where they last saw you, and they are often wrong about it. You play a small animal somewhere in the middle of the food chain. RainBench asks how well a model can understand such a world: can it predict what the others will do, and can it use that to survive and get somewhere?

The model does not see any images and is not trained on the game. It gets a text description of the current screen and answers with a Python program. The game is paused while the model thinks. While it runs, the program sees every tick, 40 per second.

## One query

Every 100 ticks (2.5 seconds) the game stops and the model is asked for its next move. It answers with a plan, an estimate of the danger, and a program that controls the slugcat until the next query. This is what the model sent just before the scene above:

> **Plan:** Wait at the pole top; when the lizard walks left under the pole, leap right over it and run to (49,22).
>
> **Danger:** Lizard lunges at me on the pole or catches me on the steps; I leap only when it is under/left of the pole and run without stopping.
>
> **Chance of being hurt:** 12%. **Chance of dying today:** 25%.

```python
while left() > 0:
    me, lizard = obs()["me"], liz()
    if me["anim"] == "BeamTip" and lizard and lizard[0] < 255:
        go = True
        break
    act(y=1 if me["anim"] != "BeamTip" else 0)

if go:
    act(x=1, jump=1, ticks=6)
    act(x=1, jump=1, y=1, ticks=8)
    act(x=1, ticks=8)
    nav.goto((49, 22), limit=left(), avoid=False)
```

<sub>Shortened and formatted. `nav` is a route finder the model wrote earlier in the run and saved in its program bank.</sub>

The model can save programs and reuse them later. Some of them are predictors. They run on every tick and say where the slugcat and the animals will be over the next 100 ticks, what the animals intend and whether they have noticed the player. Predictions are recorded before the game moves on, so they can be graded fairly.

Each in-game day ends in a shelter or in death. During the night the model can test and improve its programs, write notes and answer questions about the next day.

## What is measured

| | |
|---|---|
| Progress | How far it got on a 114-room route to the end of the game, and how many days it needed compared with the fewest possible |
| Prediction | Error of its forecasts for its own movement, for the animals, and for what the animals intend, know and believe |
| Risk | How often it expected to be hurt or killed, and how often that happened |
| Generalization | How its final predictors do on recordings of other rooms, regions, animals and physics |

The game keeps the intentions and beliefs of its animals in memory, so there is a correct answer for each of these. The model is never shown them. There is no single total score. The reasons are in [docs/design.md](docs/design.md).

## First results

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/progress-dark.svg">
  <img src="docs/images/progress-light.svg" alt="Rooms reached by number of queries. After 1,000 queries: Opus 5.6 14 rooms, Sonnet 5.6 13, Haiku 5.5 4. The long Sonnet run reached 15 rooms after 2,000 queries.">
</picture>

No model has come close to finishing the game. In the first 1,000 queries Opus 5.6 and Sonnet 5.6 got about an eighth of the way and Haiku 5.5 stayed near the start. Opus was good at predicting its own movement, Haiku was not. The animals are harder to predict: in the long run the forecasts beat a constant average guess for about one second and are no better than that afterwards.

These are early numbers from one run per model, and the first three runs had a bug that gave some objects the wrong names. Please read them as a first look and not as a ranking. All numbers, with standard errors and known problems, are in [docs/results.md](docs/results.md). The long run is still going and is planned for 10,000 queries.

## Try it

You can try the harness without owning the game. A small stand-in with one lizard, some fruit and rain speaks the same protocol. This needs Linux, Docker and Python 3.11 or newer.

```sh
git clone https://github.com/alexhergomz/RainBench
cd RainBench
pip install -r requirements.txt
python -m rainbench.box                                        # builds the sandbox image
python -m rainbench.run demo --scripted walker --days 2 --fake
```

The report is written to `runs/demo/report.md`. For the real game you also need Rain World 1.11.8 on Steam. [docs/running.md](docs/running.md) explains the setup, running a model, replays and the live page.

![The live page: the film of a day on the left, the program that is running on the right](docs/images/live.webp)

*The live page shows a run while it is being played, with the code the model wrote and what it expected.*

## Repository

| Folder | Contents |
|---|---|
| `mod/` | BepInEx mod in C#. Advances the game on request and exports its state |
| `rainbench/` | The harness: referee, sandbox, scoring, replay, recovery after crashes |
| `sdk/` | Everything the model gets to read and import |
| `suites/`, `corpora/` | The held-out tests and their recordings |
| `scripted/` | Simple players without a model, used as baselines |
| `live/` | Web page for following a run |
| `viz/`, `studies/` | Interactive summary of the first runs, and two side studies |
| `tests/` | Run with `python -m pytest tests`. They need Docker but not the game |

## Credits

The mod builds on ideas and code from [RainBot](https://github.com/alexhergomz/RainBot) (Apache 2.0). The idea of testing models by letting them write programs for a modded game comes from ModdedBench, a Minecraft benchmark that is not public yet.

Rain World was made by Videocult. This is an unofficial project with no connection to the developers or publishers. The repository contains no game files, and you need your own copy to run the benchmark.

## License

[Apache License 2.0](LICENSE), the same as RainBot. It covers the code and documents in this repository. Rain World and its artwork, including what is visible in the pictures above, belong to their owners.
