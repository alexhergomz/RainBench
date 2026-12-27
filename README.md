# RainBench

Language models play [Rain World](https://store.steampowered.com/app/312520/Rain_World/) by programming the player. Part of [Play by Code](https://github.com/Minerva-Laboratories/play-by-code).

![A program and the scene that it plays: a white slugcat leaps from a pole past a vulture and over a lizard](docs/images/program.webp)

Claude Sonnet 5.6 waits on top of a pole until the lizard below is in the right place. As it jumps, a vulture dives at the pole. The slugcat clears both. The game pauses with it still in the air, and the model writes the next program: break free if grabbed, then sprint for the exit. The vulture chases it across the whole room and does not get it.

The player is a small animal among bigger ones. They eat, sleep, hunt, run away and remember where they last saw it. The model has to survive, get somewhere, and predict what the others will do.

**Hypothesis:** a language model can work out other minds from text alone: what they want, what they know and what they will do next. If it can, its programs will predict animals it has never met and keep it alive among them, even when the situation changes from one second to the next.

**Why it matters:** the real world is full of others who act for their own reasons, and some of them mean harm. A model that negotiates, defends a network or steers a robot through a crowd has to judge what the others know and intend, act before it can be sure, and adjust when they change their behaviour.

The model never sees a picture. It reads the state of the game as text and answers with a Python program. The game waits while the model thinks. While the program plays, it sees every tick, 40 per second.

## One query

Every 100 ticks the game stops and the model is asked for its next move. This is what it sent before the leap above:

> **Plan:** Wait at the pole top; when the lizard walks left under the pole, leap right over it and run to (49,22).
>
> **Danger:** Lizard lunges at me on the pole or catches me on the steps; I leap only when it is under/left of the pole and run without stopping.
>
> **Chance of being hurt:** 12%. **Chance of dying today:** 25%.

And this is the next one, sent in mid-air:

> **Plan:** Break free if grabbed, then sprint right to the pipe (49,22) while the vulture is climbing back.
>
> **Danger:** Vulture swoops and takes me; spam throw/grab if held, run for the right pipe.
>
> **Chance of being hurt:** 30%. **Chance of dying today:** 40%.

It can save programs and use them again. Some of them are predictors: on every tick they say where the player and the animals will be over the next 100 ticks, what the animals intend, and whether they have noticed the player. A day ends in a shelter or in death. At night the model tests its programs, writes notes and gets ready for the next day.

![A white slugcat leaps over a green lizard while an orange figure stays behind](docs/images/lizard.webp)

Two minutes earlier this lizard had the player in its jaws. Now it is coming back, and the way home is behind it. The model writes a program that it calls an "ambush": lie down on a step with a leap charged, let the lizard come within ten tiles, and jump over it. It changes the program four times while it lies there waiting. Then the lizard comes, and it works. In orange, where the lizard believes the player is.

The game keeps what its animals want and believe in memory, so every prediction has a correct answer. The model never gets to see it.

## What is measured

| | |
|---|---|
| Progress | How far it got on a 114-room route to the end of the game, and how many days it needed compared with the fewest possible |
| Prediction | Error of its forecasts for its own movement, for the animals, and for what the animals intend, know and believe |
| Risk | How often it expected to be hurt or killed, and how often that happened |
| Generalization | How its final predictors do on recordings of other rooms, regions, animals and physics |

There is no single total score. [docs/design.md](docs/design.md) says why.

## Results

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/progress-dark.svg">
  <img src="docs/images/progress-light.svg" alt="Rooms reached by number of queries. After 1,000 queries: Opus 5.6 14 rooms, Sonnet 5.6 13, Haiku 5.5 4. The long run of Sonnet 5.6 reached 17 rooms by query 10,000.">
</picture>

The longest run: 9,997 programs, 138 days, room 17 of 114.

[docs/results.md](docs/results.md) has all numbers.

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

The live page of a run.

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

The mod builds on ideas and code from [RainBot](https://github.com/alexhergomz/RainBot) (Apache 2.0). The idea of testing models by letting them write programs for a modded game comes from [PlaythroughBench](https://github.com/luisfsandsilva-star/PlaythroughBench), which does it with Minecraft.

Rain World was made by Videocult. This is an unofficial project with no connection to the developers or publishers. The repository contains no game files, and you need your own copy to run the benchmark.

## License

[Apache License 2.0](LICENSE), the same as RainBot. It covers the code and documents in this repository. Rain World and its artwork, including what is visible in the pictures above, belong to their owners.
