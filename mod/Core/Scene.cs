using System;
using System.Collections.Generic;
using System.Globalization;
using RWCustom;
using UnityEngine;

namespace RainBench
{
    /// <summary>
    /// Sets up a test situation: moves the slugcat into a room through the game's own pipe entry, then sets position,
    /// needs, rain timer, creatures and objects from a seed. For recording and grading only; the model has no access.
    /// Shortened from RainBot's Reset (which also held the training curriculum).
    /// </summary>
    internal sealed class Scene
    {
        public enum Status { Pending, Done, Failed }
        private enum Phase { Begin, Loading, Transit, Settle }

        private readonly Dictionary<string, string> _spec = new Dictionary<string, string>();
        private Phase _phase;
        private AbstractRoom _target;
        private int _ticks, _settle;
        private System.Random _rng;
        public string Error { get; private set; }

        private static readonly HashSet<string> Known = new HashSet<string>
        { "room", "pos", "food", "karma", "karma_cap", "timer_left", "creatures", "spawn", "items", "seed" };

        public Scene(string[] parts)
        {
            for (int i = 1; i < parts.Length; i++)
            {
                int eq = parts[i].IndexOf('=');
                if (eq <= 0 || !Known.Contains(parts[i].Substring(0, eq))) throw new ArgumentException("bad scene key: " + parts[i]);
                _spec[parts[i].Substring(0, eq)] = parts[i].Substring(eq + 1);
            }
            _rng = new System.Random(Get("seed", 0) * 7919 + 17);
        }

        private static int Int(string s) { return int.Parse(s, NumberStyles.Integer, CultureInfo.InvariantCulture); }
        private int Get(string k, int otherwise) { return _spec.ContainsKey(k) ? Int(_spec[k]) : otherwise; }

        /// <summary>Called before each tick while it is Pending. The slugcat gets neutral input.</summary>
        public Status Step(Player p, RainWorldGame game)
        {
            try
            {
                if (p.dead) return Fail("the slugcat is dead");
                if (++_ticks > 1600) return Fail("timeout in phase " + _phase);
                switch (_phase)
                {
                    case Phase.Begin:
                        _target = _spec.ContainsKey("room") ? game.world.GetAbstractRoom(_spec["room"]) : p.room != null ? p.room.abstractRoom : null;
                        if (_target == null) return Fail("no such room in " + game.world.name);
                        if (_target.realizedRoom == null) game.world.ActivateRoom(_target);
                        _phase = Phase.Loading;
                        return Status.Pending;
                    case Phase.Loading:
                        Room r = _target.realizedRoom;
                        if (r == null) { game.world.ActivateRoom(_target); return Status.Pending; }
                        if (!r.readyForAI || !r.ReadyForPlayer || p.inShortcut || p.room == null) return Status.Pending;
                        _phase = Phase.Transit;
                        if (p.room == r) return Status.Pending;
                        int node = Array.FindIndex(_target.nodes, n => n.type == AbstractRoomNode.Type.Exit);
                        if (node < 0) return Fail("the room has no exit to enter by");
                        FreeHands(p);
                        p.room.RemoveObject(p);
                        p.RemoveFromRoom();
                        game.shortcuts.CreatureEnterFromAbstractRoom(p, _target, node);
                        return Status.Pending;
                    case Phase.Transit:
                        if (p.inShortcut || p.room == null || p.room != _target.realizedRoom) return Status.Pending;
                        Apply(p, game, p.room);
                        if (Error != null) return Status.Failed;
                        _settle = 40;                    // let the body come to rest
                        _phase = Phase.Settle;
                        return Status.Pending;
                    default:
                        if (--_settle > 0) return Status.Pending;
                        p.controller = null;             // the intro script of the first room may still have control
                        p.sleepCounter = 0;
                        p.touchedNoInputCounter = 0;
                        p.forceSleepCounter = 0;
                        p.stillInStartShelter = false;
                        Timer(game);
                        Engine.ZeroPhases(game);
                        if (_spec.ContainsKey("seed")) UnityEngine.Random.InitState(Get("seed", 0));
                        return Status.Done;
                }
            }
            catch (Exception e) { return Fail(e.GetType().Name + ": " + e.Message); }
        }

        private Status Fail(string why) { Error = why; return Status.Failed; }

        private void Timer(RainWorldGame game)
        {
            if (!_spec.ContainsKey("timer_left")) return;
            RainCycle rc = game.world.rainCycle;
            rc.timer = Math.Max(0, rc.cycleLength - Get("timer_left", 0));
        }

        private static void FreeHands(Player p)
        {
            p.LoseAllGrasps();
            foreach (Creature.Grasp g in p.grabbedBy.ToArray()) if (g.grabber != null) g.grabber.ReleaseGrasp(g.graspUsed);
        }

        private void Apply(Player p, RainWorldGame game, Room room)
        {
            List<IntVector2> floor = Floor(room);
            IntVector2 at = room.GetTilePosition(p.mainBodyChunk.pos);
            if (_spec.ContainsKey("pos"))
            {
                string[] xy = _spec["pos"].Split(',');
                at = new IntVector2(Int(xy[0]), Int(xy[1]));
            }
            else if (floor.Count > 0) at = floor[_rng.Next(floor.Count)];
            p.SuperHardSetPosition(room.MiddleOfTile(at));
            foreach (BodyChunk b in p.bodyChunks) b.vel = Vector2.zero;
            p.standing = false;
            p.abstractCreature.pos.Tile = at;
            RoomCamera cam = game.cameras[0];
            int cp = room.CameraViewingPoint(room.MiddleOfTile(at));
            if (cam.room == room && cp >= 0 && cp != cam.currentCameraPosition) cam.MoveCamera(cp);

            if (_spec.ContainsKey("food"))
            {
                p.playerState.foodInStomach = Mathf.Clamp(Get("food", 0), 0, p.slugcatStats.maxFood);
                p.playerState.quarterFoodPoints = 0;
            }
            DeathPersistentSaveData d = game.GetStorySession.saveState.deathPersistentSaveData;
            if (_spec.ContainsKey("karma_cap")) d.karmaCap = Mathf.Clamp(Get("karma_cap", 4), 4, 9);
            if (_spec.ContainsKey("karma")) d.karma = Mathf.Clamp(Get("karma", 0), 0, d.karmaCap);
            Timer(game);
            if (_spec.ContainsKey("creatures") && _spec["creatures"] == "clear") Clear(room, p);

            foreach (KeyValuePair<string, int> kv in Pairs("spawn"))
            {
                ExtEnumBase e;
                CreatureTemplate tpl = ExtEnumBase.TryParse(typeof(CreatureTemplate.Type), kv.Key, true, out e)
                    ? StaticWorld.GetCreatureTemplate((CreatureTemplate.Type)e) : null;
                if (tpl == null) { Error = "unknown creature " + kv.Key; return; }
                for (int i = 0; i < kv.Value; i++)
                {
                    AbstractCreature ac = new AbstractCreature(game.world, tpl, null, room.GetWorldCoordinate(Far(floor, at)), game.GetNewID());
                    room.abstractRoom.AddEntity(ac);
                    ac.RealizeInRoom();
                }
            }
            foreach (KeyValuePair<string, int> kv in Pairs("items"))
                for (int i = 0; i < kv.Value; i++)
                {
                    WorldCoordinate wc = room.GetWorldCoordinate(floor.Count > 0 ? floor[_rng.Next(floor.Count)] : at);
                    AbstractPhysicalObject o;
                    if (kv.Key == "spear") o = new AbstractSpear(game.world, null, wc, game.GetNewID(), false);
                    else if (kv.Key == "rock") o = new AbstractPhysicalObject(game.world, AbstractPhysicalObject.AbstractObjectType.Rock, null, wc, game.GetNewID());
                    else if (kv.Key == "fruit") o = new DangleFruit.AbstractDangleFruit(game.world, null, wc, game.GetNewID(), room.abstractRoom.index, -1, false, null);
                    else { Error = "unknown item " + kv.Key; return; }
                    room.abstractRoom.AddEntity(o);
                    o.RealizeInRoom();
                }
        }

        private IEnumerable<KeyValuePair<string, int>> Pairs(string key)
        {
            if (!_spec.ContainsKey(key)) yield break;
            foreach (string s in _spec[key].Split(','))
            {
                string[] kv = s.Split(':');
                yield return new KeyValuePair<string, int>(kv[0], kv.Length > 1 ? Int(kv[1]) : 1);
            }
        }

        /// <summary>Open floor tiles with headroom, out of water.</summary>
        private static List<IntVector2> Floor(Room room)
        {
            List<IntVector2> l = new List<IntVector2>();
            for (int x = 1; x < room.TileWidth - 1; x++)
                for (int y = 1; y < room.TileHeight - 2; y++)
                {
                    AItile a = room.aimap.getAItile(x, y);
                    if (a.acc == AItile.Accessibility.Floor && !a.narrowSpace && !a.AnyWater
                        && room.GetTile(x, y).Terrain == Room.Tile.TerrainType.Air && room.GetTile(x, y + 1).Terrain == Room.Tile.TerrainType.Air)
                        l.Add(new IntVector2(x, y));
                }
            return l;
        }

        /// <summary>A floor tile at least 10 tiles away, so that a predator does not start on top of the slugcat.</summary>
        private IntVector2 Far(List<IntVector2> floor, IntVector2 me)
        {
            List<IntVector2> far = floor.FindAll(t => Math.Abs(t.x - me.x) + Math.Abs(t.y - me.y) >= 10);
            if (far.Count == 0) far = floor;
            return far.Count > 0 ? far[_rng.Next(far.Count)] : me;
        }

        private static void Clear(Room room, Player keep)
        {
            foreach (AbstractCreature ac in room.abstractRoom.creatures.ToArray())
            {
                if (ac == keep.abstractCreature) continue;
                if (ac.realizedCreature != null) { ac.realizedCreature.LoseAllGrasps(); ac.realizedCreature.Destroy(); }
                room.abstractRoom.RemoveEntity(ac);
                ac.Destroy();
            }
        }
    }
}
