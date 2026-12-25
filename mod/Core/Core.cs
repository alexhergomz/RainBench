using System;
using System.Diagnostics;
using BepInEx.Logging;
using UnityEngine;

namespace RainBench
{
    /// <summary>The hooks. Signatures checked against the decompiled v1.11.8 assembly.</summary>
    public sealed class Core : ICore
    {
        internal static ManualLogSource Log;
        private Link _link;
        private Engine _engine;
        private readonly Stopwatch _clock = Stopwatch.StartNew();
        private double _nextTick;
        private bool _drawing;

        public bool CanReload => _link == null || !_link.Connected;

        public void Start(ManualLogSource log)
        {
            Log = log;
            int port;
            if (!int.TryParse(Environment.GetEnvironmentVariable("RAINBENCH_PORT"), out port)) port = 54400;
            _link = new Link(port);
            _engine = new Engine(_link);
            On.RainWorldGame.ctor += OnGameCtor;
            On.RainWorldGame.Update += OnGameUpdate;
            On.RainWorldGame.GrafUpdate += OnGrafUpdate;
            On.RainWorldGame.ShutDownProcess += OnShutDown;
            On.RainWorldGame.Win += OnWin;
            On.RainWorldGame.GoToDeathScreen += OnDeath;
            On.RainWorldGame.GoToStarveScreen += OnStarve;
            On.RainWorldGame.GhostShutDown += OnEcho;
            On.RainWorldGame.ExitToVoidSeaSlideShow += OnAscend;
            On.MainLoopProcess.RawUpdate += OnRawUpdate;
            On.RWInput.PlayerInput_int += OnInput;
            On.RWInput.PlayerUIInput_int += OnUIInput;
            On.RWInput.CheckPauseButton_int_bool += OnPauseButton;
            On.Player.checkInput += OnCheckInput;
            On.Creature.Violence += OnViolence;
            On.Creature.Die += OnDie;
            On.Player.Die += OnPlayerDie;
            On.SaveState.GetSaveStateDenToUse += OnDen;
            Application.runInBackground = true;
            Log.LogMessage("listening on 127.0.0.1:" + port + ", game " + RainWorld.GAME_VERSION_STRING);
        }

        public void Stop()
        {
            On.RainWorldGame.ctor -= OnGameCtor;
            On.RainWorldGame.Update -= OnGameUpdate;
            On.RainWorldGame.GrafUpdate -= OnGrafUpdate;
            On.RainWorldGame.ShutDownProcess -= OnShutDown;
            On.RainWorldGame.Win -= OnWin;
            On.RainWorldGame.GoToDeathScreen -= OnDeath;
            On.RainWorldGame.GoToStarveScreen -= OnStarve;
            On.RainWorldGame.GhostShutDown -= OnEcho;
            On.RainWorldGame.ExitToVoidSeaSlideShow -= OnAscend;
            On.MainLoopProcess.RawUpdate -= OnRawUpdate;
            On.RWInput.PlayerInput_int -= OnInput;
            On.RWInput.PlayerUIInput_int -= OnUIInput;
            On.RWInput.CheckPauseButton_int_bool -= OnPauseButton;
            On.Player.checkInput -= OnCheckInput;
            On.Creature.Violence -= OnViolence;
            On.Creature.Die -= OnDie;
            On.Player.Die -= OnPlayerDie;
            Puppet.On = false;
            On.SaveState.GetSaveStateDenToUse -= OnDen;
            if (_link != null) _link.Dispose();
        }

        internal static string ProcessName(ProcessManager m)
        {
            return m != null && m.currentMainLoop != null && m.currentMainLoop.ID != null ? m.currentMainLoop.ID.value : "none";
        }

        private void OnGameCtor(On.RainWorldGame.orig_ctor orig, RainWorldGame self, ProcessManager m)
        {
            _engine.OnNewGame();
            orig(self, m);
        }

        private void OnGameUpdate(On.RainWorldGame.orig_Update orig, RainWorldGame self) { _engine.OnUpdate(orig, self); }

        /// <summary>Runs extra ticks in this frame while the host is waiting for them.</summary>
        private void OnRawUpdate(On.MainLoopProcess.orig_RawUpdate orig, MainLoopProcess self, float dt)
        {
            if (!_drawing)
            {
                // The low frame rate keeps the machine cool. Many ticks can still run in one frame.
                // Not in Start: while plugins load there may be no graphics device yet, and Unity then crashes on vSyncCount.
                _drawing = true;
                QualitySettings.vSyncCount = 0;
                Application.targetFrameRate = 40;
            }
            RainWorldGame game = self as RainWorldGame;
            if (game == null)
            {
                if (self.manager != null && self == self.manager.currentMainLoop) _engine.OnMenuFrame(self.manager);
                orig(self, dt);
                return;
            }
            orig(self, Mathf.Min(dt, 0.1f));
            if (_engine.Speed > 0 && _engine.Speed <= 40) return;           // the game already runs 40 ticks per second by itself
            double until = _clock.Elapsed.TotalSeconds + 0.1;
            while (game == game.manager.currentMainLoop && game.processActive && _clock.Elapsed.TotalSeconds < until)
            {
                if (_engine.Speed > 0)
                {
                    double now = _clock.Elapsed.TotalSeconds;
                    if (now < _nextTick) { System.Threading.Thread.Sleep(1); continue; }
                    _nextTick = Math.Max(_nextTick + 1.0 / _engine.Speed, now - 0.1);
                }
                game.Update();
            }
        }

        private void OnGrafUpdate(On.RainWorldGame.orig_GrafUpdate orig, RainWorldGame self, float t)
        {
            if (!_engine.Render) return;
            // Drawing must not use up the simulation's random numbers.
            UnityEngine.Random.State state = UnityEngine.Random.state;
            try { orig(self, t); }
            finally { UnityEngine.Random.state = state; }
        }

        private void OnShutDown(On.RainWorldGame.orig_ShutDownProcess orig, RainWorldGame self)
        {
            try { _engine.OnShutDown(self); } catch (Exception e) { Log.LogError("session end: " + e); }
            orig(self);
        }

        private void OnWin(On.RainWorldGame.orig_Win orig, RainWorldGame self, bool malnourished, bool fromWarpPoint)
        {
            _engine.NoteReason("sleep");
            orig(self, malnourished, fromWarpPoint);
        }

        private void OnDeath(On.RainWorldGame.orig_GoToDeathScreen orig, RainWorldGame self) { _engine.NoteReason("death"); orig(self); }
        private void OnStarve(On.RainWorldGame.orig_GoToStarveScreen orig, RainWorldGame self) { _engine.NoteReason("starve"); orig(self); }

        /// <summary>Input for the slugcat, set by the host. The game's own input processing still applies.</summary>
        private Player.InputPackage OnInput(On.RWInput.orig_PlayerInput_int orig, int player)
        {
            Player.InputPackage k = orig(player);
            if (!_engine.Injecting || player != 0) return k;
            Engine.Input a = _engine.Now;
            k.x = a.X; k.y = a.Y; k.jmp = a.Jump; k.thrw = a.Throw; k.pckp = a.Grab;
            k.analogueDir = Vector2.zero;
            k.mp = k.spec = k.crouchToggle = false;
            return k;
        }

        private Player.InputPackage OnUIInput(On.RWInput.orig_PlayerUIInput_int orig, int player)
        {
            Player.InputPackage k = orig(player);
            if (_engine.Screens.Press && player <= 0) { k.jmp = k.thrw = true; k.x = k.y = 0; k.analogueDir = Vector2.zero; }
            return k;
        }

        private bool OnPauseButton(On.RWInput.orig_CheckPauseButton_int_bool orig, int player, bool inMenu) { return inMenu && orig(player, inMenu); }

        private void OnCheckInput(On.Player.orig_checkInput orig, Player self)
        {
            orig(self);
            if (self.playerState != null && self.playerState.playerNumber == 0 && self.controller == null) _engine.NoteConsumed();
        }

        /// <summary>Damage events with their source: the owner of the body part, or whoever threw the weapon.</summary>
        private void OnViolence(On.Creature.orig_Violence orig, Creature self, BodyChunk source, Vector2? dir, BodyChunk hitChunk,
                                PhysicalObject.Appendage.Pos hitAppendage, Creature.DamageType type, float damage, float stunBonus)
        {
            orig(self, source, dir, hitChunk, hitAppendage, type, damage, stunBonus);
            PhysicalObject by = source != null ? source.owner : null;
            Weapon w = by as Weapon;
            if (w != null && w.thrownBy != null) by = w.thrownBy;
            Json j = new Json();
            j.Open('{').Put("to", Id(self)).Put("by", Id(by)).Put("kind", type != null ? type.value : null).Put("damage", damage).Close('}');
            _engine.NoteHit(j.ToString());
        }

        private void OnDie(On.Creature.orig_Die orig, Creature self) { if (Puppet.MayDie) orig(self); }
        private void OnPlayerDie(On.Player.orig_Die orig, Player self) { if (Puppet.MayDie) orig(self); }

        private void OnEcho(On.RainWorldGame.orig_GhostShutDown orig, RainWorldGame self, GhostWorldPresence.GhostID id) { _engine.NoteReason("echo"); orig(self, id); }
        private void OnAscend(On.RainWorldGame.orig_ExitToVoidSeaSlideShow orig, RainWorldGame self) { _engine.NoteReason("ascended"); orig(self); }

        private static int Id(PhysicalObject o)
        {
            if (o == null || o.abstractPhysicalObject == null) return -2;
            return o is Player ? -1 : o.abstractPhysicalObject.ID.number;
        }

        private string OnDen(On.SaveState.orig_GetSaveStateDenToUse orig, SaveState self)
        {
            return _engine.Den != null && self.cycleNumber == 0 ? _engine.Den : orig(self);
        }
    }
}
