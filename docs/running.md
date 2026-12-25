# Running RainBench

## Requirements

- Linux with systemd and Docker
- Python 3.11 or newer, and `pip install -r requirements.txt`
- Rain World 1.11.8 on Steam, with BepInEx installed and Proton Experimental
- .NET 8 SDK to build the mod
- ffmpeg for replays and the live page
- the `claude` command line tool to run Claude models. Other models can be connected through MCP, see below

The tests and the stand-in game only need Python and Docker.

## Setup

```sh
python -m rainbench.box                 # sandbox image for the model's programs
python -m rainbench.box --lab           # optional: image with PyTorch, about 7 GB
python -m rainbench.game setup          # creates game/ with links to your Steam install
./mod/build.sh                          # builds the mod and copies it into game/
python -m rainbench.game check          # starts the game, plays for a few seconds, stops it
```

The Steam install and its save files are only read. The benchmark has its own Wine prefix and save files in `game/`. If the .NET SDK is not in `.toolchain/dotnet`, set `DOTNET_ROOT`. If Rain World is not in the default Steam library, set `RAINWORLD_DIR`.

To choose a graphics card, limit the speed of the game or share the computer with other jobs, copy `machine.example.json` to `machine.json`. All settings are described in `rainbench/machine.py`.

## Running a model

```sh
python -m rainbench.bench claude-opus-5-6                 # default benchmark: learn, transfer, held-out tests
python -m rainbench.bench --full claude-opus-5-6          # one attempt at the whole game, 1,000 queries
python -m rainbench.bench --long claude-sonnet-5-6 10000  # one run of any length
```

For a single run with your own settings:

```sh
python -m rainbench.run NAME --model claude-opus-5-6 --every 100 --chunks 100 --days 5
python -m rainbench.run NAME --scripted walker --days 20      # a scripted player
```

1,000 queries with Sonnet took about two and a half hours, without counting waits for usage limits. If the game or the computer crashes, start the same `--long` command again and it continues from the last night. Nothing the model did on the interrupted day is kept, and its queries are refunded.

`rainbench/server.py` is an ordinary MCP server on stdio. Any MCP client can use it to connect another model.

## Results

```sh
python -m rainbench.grade runs/NAME            # writes results.json and report.md
python -m rainbench.nmse runs/NAME             # forecast errors
python -m rainbench.completion runs/NAME       # progress and score
python -m rainbench.risk runs/NAME             # stated risk against what happened
python -m rainbench.evaluate run runs/NAME     # held-out tests with the frozen programs
```

Grading uses only the files of the run, so it can be repeated at any time.

## Replays

```sh
python -m rainbench.replay runs/NAME --day 1                                     # a whole day at 4x speed
python -m rainbench.replay runs/NAME --day 1 --from 8000 --to 9000 --every 2     # one moment in real time
```

Replays are drawn by the real game. By default they show the names of the creatures, where each creature believes the player is, and what the model predicted. Use `--plain` to turn this off.

## Live page

`python live/server.py --password` sets a password and `python live/server.py` serves the page on port 8377 of the local machine. It shows video of the current run, the program that is running, the model's notes and plans, scores and highlights of each finished day.

`live/tunnel.sh` makes the page reachable from the internet through a Cloudflare quick tunnel. It expects the `cloudflared` binary in `.toolchain/cloudflared/`. The page stays behind the password, and the address changes with every start. `sh live/tunnel.sh stop` takes it offline.

Video needs the file `live/pictures`, which can be empty. Sound needs PipeWire.

## Tests

```sh
python -m pytest tests           # with the stand-in game
python -m tests.live             # checks the mod in the real game, about a minute
```
