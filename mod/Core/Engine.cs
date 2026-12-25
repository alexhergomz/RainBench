using System;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;

namespace RainBench
{
    /// <summary>
    /// Handles requests from the host, one reply each. The game is paused unless a request needs ticks, so the
    /// model can take as long as it wants.
    ///
    ///   status                          where the game is
    ///   start slugcat=White seed=7 [den=SU_S01]   a new story; the reply is the first state
    ///   load slugcat=White seed=7 session=3 tick=9000   next cycle of the saved story, after a fresh launch
    ///   step X Y JUMP THROW GRAB TICKS  hold this input for TICKS ticks; the reply has one row for each tick
    ///   continue                        after a sleep or a death: go on to the next cycle
    ///   room | region | progress        static data
    ///   scene key=value ...             a test situation (Scene.cs)
    ///   law gravity=0.8 run=1.2         changed physics for the generalization tests; "law" alone restores them
    ///   frame [quality]                 a picture of this tick (Puppet.cs)
    ///   puppet on|off, pose ...         replay of a recording (Puppet.cs)
    ///   speed N | render on|off         ticks per second (0 = no limit), drawing
    ///
    /// When a cycle ends inside a step, the reply has fewer rows and "end": sleep, death, starve, echo (a meeting with an echo ends the
    /// cycle) or ascended (the end of the story).
    /// </summary>
    internal sealed class Engine
    {
        public struct Input { public int X, Y; public bool Jump, Throw, Grab; }

        public readonly Screens Screens = new Screens();
        public Input Now;
        public bool Injecting, Render = true;
        public int Speed;
        private readonly Link _link;
        private readonly List<string> _hits = new List<string>();
        private Json _rows;
        private int _left, _deadTicks, _lostTicks, _tick, _session;
        private bool _consumed;
        private bool _owing;                     // a step is still waiting for its reply
        private Scene _scene;
        private string _waiting;                 // request waiting for the first tick of a session
        private string _end, _reason;            // how the last session ended; why the current one is ending
        private RainWorldGame _game;
        private string _mapped;                  // room whose geometry was sent last
        private const int Drowned = 6000;        // ticks after the start of the rain
        private int _seed;
        public string Den;
        private float _gravity = 1f, _run = 1f;
        private readonly Dictionary<Room, float> _bent = new Dictionary<Room, float>();        // factor currently applied
        private readonly Dictionary<Player, float> _bentPlayers = new Dictionary<Player, float>();

        public Engine(Link link) { _link = link; }

        /// <summary>Whether ticks are needed, so this frame should run more of them.</summary>
        public bool Busy => _left > 0 || _scene != null || _waiting != null;

        // -- the tick --------------------------------------------------------------------------------------------------

        public void OnUpdate(On.RainWorldGame.orig_Update orig, RainWorldGame game)
        {
            Player p = Sim(game);
            if (p == null)
            {
                // Loading, a pause between processes, or a slugcat that was destroyed.
                Injecting = true;
                Now = default(Input);
                orig(game);
                if (game.manager.upcomingProcess == null && game.Players.Count > 0 && game.Players[0].state.dead && ++_deadTicks > 80) Die(game);
                else if (_game == game && game.manager.upcomingProcess == null && !game.GamePaused && ++_lostTicks == 200)
                {
                    // For example dragged into a den. It will not come back and the host is waiting for a reply.
                    AbstractCreature ac = game.Players.Count > 0 ? game.Players[0] : null;
                    Core.Log.LogMessage("the slugcat left the world: " + (ac == null ? "none" : ac.pos + " dead " + ac.state.dead + " in den " + ac.InDen
                        + " realized " + (ac.realizedCreature != null)) + ", paused " + game.GamePaused + ", next " + game.manager.upcomingProcess);
                    NoteReason("death");
                    Die(game);
                }
                return;
            }
            _lostTicks = 0;
            if (game != _game) { _game = game; _session++; _end = null; _reason = null; _deadTicks = 0; _mapped = null; }
            if (_waiting != null) { _waiting = null; Screens.Advance = false; Observe(p, game); }

            if (_scene != null) { StepScene(orig, game, p); return; }
            while (_left == 0)
            {
                string req = _link.Receive(20);
                if (req == null) return;                     // no request, so the game stays paused
                try { Serve(req, game, p); }
                catch (Exception e) { Error(e.GetType().Name + ": " + e.Message); }
                if (_scene != null || _waiting != null) return;
            }

            Bend(game, p);
            _consumed = false;
            Injecting = true;
            orig(game);
            _tick++;
            _left--;
            // The game may have removed the slugcat in this tick. Its last row is then skipped.
            if (Sim(game) == p) AddRow(game, p);
            if (p.dead && ++_deadTicks > 40) Die(game);
            // Being bitten is not always fatal. The game shows "game over" while a predator holds the slugcat and reverts it if the grip ends,
            // so it counts as alive until the game kills it. This limit is only for places that the rain never reaches.
            else if (!p.dead && Puppet.MayDie && p.dangerGrasp != null && game.world.rainCycle.timer > game.world.rainCycle.cycleLength + Drowned) { NoteReason("death"); Die(game); }
            // If this tick ended the cycle, OnShutDown sends the reply, since it knows the outcome.
            if (_left == 0 && _owing && game.manager.upcomingProcess == null) Reply(null);
        }

        private void StepScene(On.RainWorldGame.orig_Update orig, RainWorldGame game, Player p)
        {
            Scene.Status s = _scene.Step(p, game);
            Injecting = true;
            Now = default(Input);
            if (s == Scene.Status.Pending) { Bend(game, p); orig(game); return; }
            string error = _scene.Error;
            _scene = null;
            _mapped = null;
            if (s == Scene.Status.Failed) Error(error);
            else Observe(p, game);
        }

        /// <summary>Player 0 if this update is a tick of the simulation, else null.</summary>
        private static Player Sim(RainWorldGame g)
        {
            if (!g.IsStorySession || g.GamePaused || !g.processActive || g.world == null || g.Players.Count == 0) return null;
            if (g.manager.upcomingProcess != null) return null;
            Player p = g.Players[0].realizedCreature as Player;
            return p != null && (p.room != null || p.inShortcut) && g.cameras[0].room != null ? p : null;
        }

        private static void Die(RainWorldGame game)
        {
            if (game.manager.upcomingProcess == null) game.GoToDeathScreen();
        }

        public void NoteConsumed() { _consumed = true; }
        public void NoteHit(string json) { if (_left > 0) _hits.Add(json); }
        public void NoteReason(string r) { if (_reason == null) _reason = r; }

        private void AddRow(RainWorldGame game, Player p)
        {
            if (_rows == null) _rows = new Json();
            // Reading a creature's beliefs must not use up the simulation's random numbers.
            UnityEngine.Random.State state = UnityEngine.Random.state;
            string map = null;
            try
            {
                if (!p.inShortcut && p.room != null && p.room.abstractRoom.name != _mapped)
                {
                    map = Snapshot.Geometry(p.room);
                    _mapped = p.room.abstractRoom.name;
                }
                Snapshot.Row(_rows, game, p, _tick, Now, _consumed, _hits, map);
            }
            finally { UnityEngine.Random.state = state; }
            _hits.Clear();
        }

        /// <summary>Send the collected rows as the answer to a step.</summary>
        private void Reply(string end)
        {
            string rows = _rows != null ? _rows.ToString() : "";
            _rows = null;
            _left = 0;
            _owing = false;
            Json j = new Json();
            j.Open('{').Put("session", _session).Put("end", end).Key("rows").Raw("[" + rows + "]");
            if (end != null && _progress != null) j.Key("progress").Raw(_progress);
            _link.Send(j.Close('}').ToString());
        }

        /// <summary>The current state without a tick, as the answer to start, continue and scene.</summary>
        private void Observe(Player p, RainWorldGame game)
        {
            _consumed = false;
            Now = default(Input);
            AddRow(game, p);
            Reply(null);
        }

        private void Error(string why) { _link.Send(new Json().Open('{').Put("error", why).Close('}').ToString()); }

        private string _progress;

        /// <summary>The story session is over. The save is already written at this point.</summary>
        public void OnShutDown(RainWorldGame game)
        {
            if (game != _game) return;
            _end = _reason ?? "quit";
            _game = null;
            Injecting = false;
            _bent.Clear();
            _bentPlayers.Clear();
            try
            {
                Json j = new Json();
                Snapshot.Progress(j, game.GetStorySession.saveState);
                _progress = j.ToString();
            }
            catch (Exception e) { Core.Log.LogWarning("progress: " + e.Message); }
            if (_scene != null) { _scene = null; Error("the cycle ended during the scene"); }
            else if (_owing) Reply(_end);
        }

        // -- requests --------------------------------------------------------------------------------------------------

        private void Serve(string req, RainWorldGame game, Player p)
        {
            string[] a = req.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            switch (a.Length > 0 ? a[0] : "")
            {
                case "step":
                    Now = new Input
                    {
                        X = Math.Sign(int.Parse(a[1])), Y = Math.Sign(int.Parse(a[2])),
                        Jump = a[3] == "1", Throw = a[4] == "1", Grab = a[5] == "1"
                    };
                    _left = Math.Max(1, Math.Min(400, int.Parse(a[6])));
                    _owing = true;
                    break;
                case "scene": _scene = new Scene(a); break;
                case "frame": _link.Send(Film.Frame(game, a.Length > 1 ? int.Parse(a[1]) : 85)); break;
                case "pose": Puppet.Pose(a, game, p); Ok(); break;
                case "room":
                    if (p.room == null) Error("in a pipe"); else _link.Send(Snapshot.Geometry(p.room));
                    break;
                case "region": _link.Send(Snapshot.Region(game.world)); break;
                case "continue": Error("the cycle is not over"); break;
                default: Common(a, game.manager); break;
            }
        }

        /// <summary>Requests that work on any screen.</summary>
        private void Common(string[] a, ProcessManager m)
        {
            Json j = new Json();
            switch (a.Length > 0 ? a[0] : "")
            {
                case "status":
                    j.Open('{').Put("process", Core.ProcessName(m)).Put("playing", _game != null).Put("end", _end)
                     .Put("session", _session).Put("tick", _tick).Put("version", RainWorld.GAME_VERSION_STRING).Close('}');
                    _link.Send(j.ToString());
                    break;
                case "progress":
                    SaveState ss = m.rainWorld.progression.currentSaveState;
                    if (_game != null) ss = _game.GetStorySession.saveState;
                    if (ss == null) { Error("no story"); break; }
                    Snapshot.Progress(j, ss);
                    _link.Send(j.ToString());
                    break;
                case "start":
                case "load": StartStory(a, m); break;
                case "law":
                    _gravity = _run = 1f;
                    foreach (string s in a)
                    {
                        if (s.StartsWith("gravity=")) _gravity = Num(s);
                        if (s.StartsWith("run=")) _run = Num(s);
                    }
                    Ok();
                    break;
                case "puppet": Puppet.On = a[1] == "on"; Puppet.Forget(); Ok(); break;
                case "speed": Speed = int.Parse(a[1]); Ok(); break;
                case "render": Render = a[1] == "on"; Ok(); break;
                default: Error("unknown request"); break;
            }
        }

        private void Ok() { _link.Send("{\"ok\":true}"); }
        private static float Num(string kv) { return float.Parse(kv.Substring(kv.IndexOf('=') + 1), CultureInfo.InvariantCulture); }

        /// <summary>Once per frame outside a story: menus, sleep and death screens.</summary>
        public void OnMenuFrame(ProcessManager m)
        {
            Screens.Update(m);
            if (_waiting != null || _game != null || m.currentMainLoop is RainWorldGame) return;
            string req = _link.Receive(5);
            if (req == null) return;
            try
            {
                if (req.StartsWith("continue"))
                {
                    if (_end == null) Error("no cycle has ended");
                    else { _waiting = req; Screens.Advance = true; }
                }
                // The cycle ended between two steps. The next step reports it without rows.
                else if (_end != null && (req.StartsWith("step") || req.StartsWith("scene"))) Reply(_end);
                else Common(req.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries), m);
            }
            catch (Exception e) { Error(e.GetType().Name + ": " + e.Message); }
        }

        /// <summary>A new story without the menu and the intro film, as SlugcatSelectMenu.StartGame does it.</summary>
        private void StartStory(string[] a, ProcessManager m)
        {
            string slug = "White";
            bool load = a[0] == "load";
            int session = 0, tick = _tick;
            Den = null;
            _seed = 0;
            foreach (string s in a)
            {
                if (s.StartsWith("slugcat=")) slug = s.Substring(8);
                if (s.StartsWith("seed=")) _seed = int.Parse(s.Substring(5));
                if (s.StartsWith("den=")) Den = s.Substring(4);
                if (s.StartsWith("session=")) session = int.Parse(s.Substring(8));
                if (s.StartsWith("tick=")) tick = int.Parse(s.Substring(5));
            }
            if (Core.ProcessName(m) == "Initialization" || m.upcomingProcess != null) { Error("the game is not ready"); return; }
            ExtEnumBase e;
            if (!ExtEnumBase.TryParse(typeof(SlugcatStats.Name), slug, false, out e)) { Error("unknown slugcat"); return; }
            if (Den != null && !RainWorld.roomNameToIndex.ContainsKey(Den)) { Error("unknown den"); return; }
            SlugcatStats.Name name = (SlugcatStats.Name)e;
            if (load && !m.rainWorld.progression.IsThereASavedGame(name)) { Error("no saved story"); return; }
            m.rainWorld.inGameSlugCat = name;
            m.arenaSitting = null;
            PlayerGraphics.customColors = null;
            m.rainWorld.progression.currentSaveState = null;
            m.rainWorld.progression.miscProgressionData.currentlySelectedSinglePlayerSlugcat = name;
            if (!load) m.rainWorld.progression.WipeSaveState(name);
            m.menuSetup.startGameCondition = load ? ProcessManager.MenuSetup.StoryGameInitCondition.Load : ProcessManager.MenuSetup.StoryGameInitCondition.New;
            _session = session;                  // the random numbers of a cycle depend on it
            _tick = tick;
            _reason = "quit";
            _waiting = "start";
            m.RequestMainProcessSwitch(ProcessManager.ProcessID.Game);
        }

        // -- determinism and changed laws ------------------------------------------------------------------------------

        /// <summary>Every session starts from the run's seed, so the same actions meet the same world as far as the game
        /// is deterministic (rooms load on threads, so long runs can drift).</summary>
        public void OnNewGame() { unchecked { UnityEngine.Random.InitState(_seed * 1000003 + (_session + 1) * 104729); } }

        private static readonly FieldInfo[] Phases =
        {
            typeof(RainWorldGame).GetField("updateShortCut", BindingFlags.NonPublic | BindingFlags.Instance),
            typeof(RainWorldGame).GetField("updateAbstractRoom", BindingFlags.NonPublic | BindingFlags.Instance),
        };

        /// <summary>The game moves pipes every third tick and rooms in turn. Without this a scene starts at a random phase.</summary>
        public static void ZeroPhases(RainWorldGame game) { foreach (FieldInfo f in Phases) if (f != null) f.SetValue(game, 0); }

        private void Bend(RainWorldGame game, Player p)
        {
            foreach (AbstractRoom ar in game.world.abstractRooms)
                if (ar.realizedRoom != null) ar.realizedRoom.gravity *= Change(_bent, ar.realizedRoom, _gravity);
            p.slugcatStats.runspeedFac *= Change(_bentPlayers, p, _run);
        }

        /// <summary>Multiplier to apply, given the factor applied before.</summary>
        private static float Change<T>(Dictionary<T, float> done, T key, float wanted)
        {
            float before;
            if (!done.TryGetValue(key, out before)) before = 1f;
            if (before == wanted) return 1f;
            done[key] = wanted;
            return wanted / before;
        }
    }
}
