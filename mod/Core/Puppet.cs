using System;
using System.Collections.Generic;
using System.Globalization;
using UnityEngine;

namespace RainBench
{
    /// <summary>
    /// Replays a recording. Playing back the inputs alone drifts after a few hundred ticks (measured in RainBot),
    /// so every body is reset to its recorded position after each tick and the game only animates.
    /// </summary>
    internal static class Puppet
    {
        /// <summary>While on, nobody dies unless the recording says so.</summary>
        public static bool On;
        private static bool _dying;
        public static bool MayDie => !On || _dying;

        /// <summary>
        /// pose food=N karma=N rain=N dead=0|1 me=x,y,x,y grip=ID,ID ID/TYPE/DEAD/HELD=x,y,x,y... for each entity; anything not listed is removed from the room.
        /// grip: who holds something. TYPE may be PoleMimic:N, a mimic N tiles long.
        /// </summary>
        public static void Pose(string[] a, RainWorldGame game, Player p)
        {
            Room room = p.room;
            List<PhysicalObject> here = new List<PhysicalObject>();
            HashSet<int> named = new HashSet<int>(), grip = new HashSet<int>();
            for (int i = 1; i < a.Length; i++)
            {
                int cut = a[i].IndexOf('/');
                if (cut > 0) named.Add(int.Parse(a[i].Substring(0, cut)));
                else if (a[i].StartsWith("grip=") && a[i].Length > 5) foreach (string id in a[i].Substring(5).Split(',')) grip.Add(int.Parse(id));
            }
            Shown.Clear();
            if (room != null)
                foreach (List<PhysicalObject> layer in room.physicalObjects)
                    foreach (PhysicalObject o in layer)
                        if (o != p && o.abstractPhysicalObject != null) here.Add(o);
            bool die = false;
            for (int i = 1; i < a.Length; i++)
            {
                int eq = a[i].IndexOf('=');
                string key = a[i].Substring(0, eq), val = a[i].Substring(eq + 1);
                if (key == "food") p.playerState.foodInStomach = int.Parse(val);
                else if (key == "karma") game.GetStorySession.saveState.deathPersistentSaveData.karma = int.Parse(val);
                else if (key == "rain") game.world.rainCycle.timer = int.Parse(val);
                else if (key == "dead") die = val == "1";
                else if (key == "me") { if (!p.inShortcut) Move(p, Points(val)); }
                else if (key != "grip" && room != null)
                {
                    string[] k = key.Split('/');
                    int id = int.Parse(k[0]);
                    Vector2[] at = Points(val);
                    string[] kind = k[1].Split(':');
                    // The number may belong to something else in this session, so check the kind too.
                    PhysicalObject o = here.Find(x => x.abstractPhysicalObject.ID.number == id && Kind(x) == kind[0]) ?? Adopt(room, here, named, id, kind[0], at);
                    if (o != null) here.Remove(o);
                    else o = Make(room, id, kind[0], at, kind.Length > 1 ? kind[1] : null);
                    Shown.Add(new KeyValuePair<string, PhysicalObject>(kind[0] + " " + id, o));
                    if (o == null || o.room != room) continue;
                    PoleMimic pole = o as PoleMimic;
                    if (pole != null) Pole(pole, at, grip.Contains(id)); else Move(o, at);
                    Creature c = o as Creature;
                    if (c != null && k[2] == "1" && !c.dead) Kill(c);
                    bool mine = o.grabbedBy.Exists(g => g.grabber == p);
                    if (k[3] == "1" && !mine && p.FreeHand() >= 0) p.SlugcatGrab(o, p.FreeHand());
                    else if (k[3] == "0" && mine) o.AllGraspsLetGoOfThisObject(true);
                }
            }
            foreach (PhysicalObject o in here)
            {
                o.AllGraspsLetGoOfThisObject(true);
                Creature c = o as Creature;
                if (c != null) c.LoseAllGrasps();
                // The stalk of a beehive looks up its hive every tick and throws without it.
                foreach (UpdatableAndDeletable u in room.updateList) { var stalk = u as SporePlant.Stalk; if (stalk != null && stalk.sporePlant == o) stalk.Destroy(); }
                room.RemoveObject(o);
                room.abstractRoom.RemoveEntity(o.abstractPhysicalObject);
            }
            if (die && !p.dead) Kill(p);
        }

        /// <summary>Everything named in the last pose, with its body in this session.</summary>
        private static readonly List<KeyValuePair<string, PhysicalObject>> Shown = new List<KeyValuePair<string, PhysicalObject>>();

        /// <summary>Things named in the last pose that the camera does not draw, so missing objects get noticed.</summary>
        public static List<string> Unseen(RoomCamera cam)
        {
            List<string> out_ = new List<string>();
            foreach (KeyValuePair<string, PhysicalObject> s in Shown)
            {
                bool drawn = false;
                if (s.Value != null && s.Value.room == cam.room)
                    foreach (RoomCamera.SpriteLeaser l in (List<RoomCamera.SpriteLeaser>)Leasers.GetValue(cam))
                        if ((l.drawableObject == s.Value as IDrawable || s.Value.graphicsModule != null && l.drawableObject == s.Value.graphicsModule as IDrawable) && l.sprites != null)
                            foreach (FSprite f in l.sprites) if (f != null && f.isVisible && f.container != null) { drawn = true; break; }
                if (!drawn) out_.Add(s.Key);
            }
            return out_;
        }

        public static void Forget() { Shown.Clear(); }

        /// <summary>Name of a kind as used in recordings (Snapshot.Entity).</summary>
        private static string Kind(PhysicalObject o)
        {
            Creature c = o as Creature;
            return c != null ? c.Template.type.value : o.abstractPhysicalObject.type.value;
        }

        private const System.Reflection.BindingFlags Any = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic;
        private static readonly System.Reflection.FieldInfo Leasers = typeof(RoomCamera).GetField("spriteLeasers", Any);
        private static void Set(PoleMimic m, string field, object value) { typeof(PoleMimic).GetField(field, Any).SetValue(m, value); }

        private static bool Rooted(string kind) { return kind == "PoleMimic" || kind == "TentaclePlant"; }

        /// <summary>
        /// The room spawns its own fruit, pearls and plants under different numbers. One of the same kind at the same place is reused
        /// and keeps its stalk. Mimics and plants that live in a burrow are matched by the burrow.
        /// </summary>
        private static PhysicalObject Adopt(Room room, List<PhysicalObject> here, HashSet<int> named, int id, string kind, Vector2[] at)
        {
            PhysicalObject best = null;
            float near = 60f;
            foreach (PhysicalObject o in here)
            {
                if (named.Contains(o.abstractPhysicalObject.ID.number) || Kind(o) != kind) continue;
                float d;
                if (Rooted(kind))
                {
                    if (((Creature)o).abstractCreature.pos.abstractNode != Den(room, at[at.Length - 1])) continue;
                    d = 0f;
                }
                else if (o is Creature) continue;           // its looks depend on its number, so create the right one
                else d = (o.bodyChunks[0].pos - at[0]).magnitude;
                if (d < near) { near = d; best = o; }
            }
            if (best != null) best.abstractPhysicalObject.ID = new EntityID(-1, id);
            return best;
        }

        private static Vector2 Root(Room room, int node)
        {
            RWCustom.IntVector2 t = room.LocalCoordinateOfNode(node).Tile;
            return room.MiddleOfTile(t) + room.ShorcutEntranceHoleDirection(t).ToVector2() * 30f;
        }

        /// <summary>The burrow in which something rooted near this point lives.</summary>
        private static int Den(Room room, Vector2 root)
        {
            int best = -1;
            float near = float.MaxValue;
            for (int i = 0; i < room.abstractRoom.nodes.Length; i++)
            {
                if (room.abstractRoom.nodes[i].type != AbstractRoomNode.Type.Den) continue;
                float d = (Root(room, i) - root).magnitude;
                if (d < near) { near = d; best = i; }
            }
            return best;
        }

        /// <summary>Pole mimic: a pole at rest, otherwise an arm from its burrow to the recorded tip. The segments in between follow.</summary>
        private static void Pole(PoleMimic m, Vector2[] at, bool holds)
        {
            if (m.tentacle == null) { Move(m, at); return; }
            Vector2 tip = at[0];
            float d = (tip - m.rootPos).magnitude;
            m.ReleaseGrasp(0);
            m.forceIntoShortCut = 0f;
            m.stun = 0;
            m.angeredAndAggressive = 0;
            Set(m, "wantToWakeUp", false);
            if ((tip - m.tipPos).magnitude < 6f)
            {
                m.extended = 1f;
                m.tipAttached = true;
                m.mimic = 1f;
                Set(m, "wakeUpCounter", 0);
                m.huntChunk = null;
                m.huntCounter = 0;
                m.getToGoalForce = 0f;
                for (int i = 0; i < m.tentacle.tChunks.Length; i++)
                    if ((m.tentacle.tChunks[i].pos - m.room.MiddleOfTile(m.tilePositions[i])).magnitude > 40f) m.tentacle.tChunks[i].pos = m.room.MiddleOfTile(m.tilePositions[i]);
            }
            else
            {
                // It gets shorter while dragging prey home and disappears inside its burrow.
                m.extended = (at[at.Length - 1] - m.rootPos).magnitude > 45f && d < 60f ? 0f : holds ? Mathf.Clamp(1.3f * d / Mathf.Max(1f, (m.tipPos - m.rootPos).magnitude), 0.12f, 1f) : 1f;
                m.tipAttached = false;
                m.mimic = 0f;
                m.mimicDelayCounter = 0;
                Set(m, "wakeUpCounter", 20);                       // awake enough to look alive, but not to bite
                m.huntChunk = new BodyChunk(m, 0, tip, 1f, 1f);
                m.huntCounter = 60;
            }
            Shift(m.bodyChunks[0], tip);
            Shift(m.bodyChunks[1], m.extended == 0f ? at[at.Length - 1] : m.rootPos);
            m.tentacle.Tip.pos = tip;
        }

        private static void Kill(Creature c)
        {
            _dying = true;
            try { c.Die(); } finally { _dying = false; }
        }

        private static Vector2[] Points(string s)
        {
            string[] n = s.Split(',');
            Vector2[] v = new Vector2[n.Length / 2];
            for (int i = 0; i < v.Length; i++)
                v[i] = new Vector2(float.Parse(n[2 * i], CultureInfo.InvariantCulture), float.Parse(n[2 * i + 1], CultureInfo.InvariantCulture));
            return v;
        }

        /// <summary>The recorded points are spread over the chunks of the body (Snapshot.Entity); chunks between two of them are interpolated.</summary>
        private static void Move(PhysicalObject o, Vector2[] at)
        {
            BodyChunk[] b = o.bodyChunks;
            if (at.Length == 1)
            {
                Vector2 by = at[0] - b[0].pos;
                Creature c = o as Creature;
                if (c != null && c.mainBodyChunk != null) by = at[0] - c.mainBodyChunk.pos;
                foreach (BodyChunk k in b) Shift(k, k.pos + by);
                if (by.magnitude > 100f) Jumped(o);
                return;
            }
            bool far = (at[0] - b[0].pos).magnitude > 100f;
            for (int i = 0; i < b.Length; i++)
            {
                float t = b.Length > 1 ? i * (at.Length - 1f) / (b.Length - 1f) : 0f;
                int j = Math.Min((int)t, at.Length - 2);
                Shift(b[i], Vector2.Lerp(at[j], at[j + 1], t - j));
            }
            if (far) Jumped(o);
        }

        private static void Shift(BodyChunk k, Vector2 to)
        {
            Vector2 by = to - k.pos;
            k.pos = to;
            if (by.magnitude > 40f) { k.lastPos = to; k.vel = Vector2.zero; }
        }

        private static void Jumped(PhysicalObject o) { if (o.graphicsModule != null) o.graphicsModule.Reset(); }

        private static readonly HashSet<string> Told = new HashSet<string>();

        /// <summary>Index of the nearest placed object of this kind in the room settings, or -1.</summary>
        private static int Placed(Room room, string kind, Vector2 at)
        {
            int best = -1;
            float near = 200f;
            List<PlacedObject> all = room.roomSettings.placedObjects;
            for (int i = 0; i < all.Count; i++)
                if (all[i].type.value == kind && (all[i].pos - at).magnitude < near) { near = (all[i].pos - at).magnitude; best = i; }
            return best;
        }

        private static PhysicalObject Make(Room room, int id, string type, Vector2[] body, string tiles)
        {
            Vector2 at = body[0];
            try
            {
                WorldCoordinate wc = room.GetWorldCoordinate(at);
                if (Rooted(type))
                {
                    int den = Den(room, body[body.Length - 1]);
                    if (den >= 0) wc = room.LocalCoordinateOfNode(den);
                    wc.abstractNode = den;
                }
                EntityID eid = new EntityID(-1, id);
                ExtEnumBase e;
                AbstractPhysicalObject apo;
                if (ExtEnumBase.TryParse(typeof(CreatureTemplate.Type), type, true, out e) && StaticWorld.GetCreatureTemplate((CreatureTemplate.Type)e) != null)
                    apo = new AbstractCreature(room.world, StaticWorld.GetCreatureTemplate((CreatureTemplate.Type)e), null, wc, eid);
                else if (!ExtEnumBase.TryParse(typeof(AbstractPhysicalObject.AbstractObjectType), type, true, out e)) throw new Exception("unknown kind");
                else if (type == "Spear") apo = new AbstractSpear(room.world, null, wc, eid, false);
                else if (type == "DangleFruit") apo = new DangleFruit.AbstractDangleFruit(room.world, null, wc, eid, room.abstractRoom.index, -1, false, null);
                else if (type == "DataPearl") apo = new DataPearl.AbstractDataPearl(room.world, AbstractPhysicalObject.AbstractObjectType.DataPearl, null, wc, eid, -1, -1, null, DataPearl.AbstractDataPearl.DataPearlType.Misc);
                else if (type == "WaterNut") apo = new WaterNut.AbstractWaterNut(room.world, null, wc, eid, -1, -1, null, false);
                else if (type == "SeedCob")
                {
                    int plan = Placed(room, type, at);
                    apo = new SeedCob.AbstractSeedCob(room.world, null, wc, eid, room.abstractRoom.index, plan, false, plan < 0 ? null : room.roomSettings.placedObjects[plan].data as PlacedObject.ConsumableObjectData);
                }
                else if (AbstractConsumable.IsTypeConsumable((AbstractPhysicalObject.AbstractObjectType)e))
                    apo = new AbstractConsumable(room.world, (AbstractPhysicalObject.AbstractObjectType)e, null, wc, eid, -1, -1, null);
                else apo = new AbstractPhysicalObject(room.world, (AbstractPhysicalObject.AbstractObjectType)e, null, wc, eid);
                AbstractCreature born = apo as AbstractCreature;
                if (born != null && tiles != null) born.unrecognizedFlags = new List<string> { tiles };
                room.abstractRoom.AddEntity(apo);
                apo.RealizeInRoom();
                return apo.realizedObject;
            }
            catch (Exception ex) { if (Told.Add(type)) Core.Log.LogWarning("replay: no " + type + ": " + ex); return null; }
        }
    }

    /// <summary>
    /// The picture of the current tick, drawn on request into the game's own texture. Needs no window, so it also works
    /// with -batchmode, where Unity draws no frames by itself (RainBot's capture waited for the end of a frame).
    /// </summary>
    internal static class Film
    {
        private static Texture2D _read;
        private static readonly System.Reflection.FieldInfo Loading =
            typeof(ProcessManager).GetField("loadingLabel", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic);

        public static string Frame(RainWorldGame game, int quality)
        {
            UnityEngine.Random.State state = UnityEngine.Random.state;
            try
            {
                game.GrafUpdate(1f);
                // The black fade after loading runs in real time, so it would cover much of a fast replay.
                if (game.manager.fadeSprite != null) game.manager.fadeSprite.isVisible = false;
                FLabel loading = Loading.GetValue(game.manager) as FLabel;
                if (loading != null) loading.isVisible = false;
                for (int i = 0; i < Futile.GetStageCount(); i++) Futile.GetStageAt(i).Redraw(false, false);
                for (int i = 0; i < Futile.GetStageCount(); i++) Futile.GetStageAt(i).LateUpdate();
                Futile.instance.camera.Render();
            }
            finally { UnityEngine.Random.state = state; }
            RenderTexture rt = Futile.instance.camera.targetTexture, before = RenderTexture.active;
            if (_read == null || _read.width != rt.width || _read.height != rt.height)
            {
                if (_read != null) UnityEngine.Object.Destroy(_read);
                _read = new Texture2D(rt.width, rt.height, TextureFormat.RGB24, false);
            }
            RenderTexture.active = rt;
            _read.ReadPixels(new Rect(0, 0, rt.width, rt.height), 0, 0, false);
            RenderTexture.active = before;
            RoomCamera cam = game.cameras[0];
            Json j = new Json();
            j.Open('{').Put("w", rt.width).Put("h", rt.height).Put("room", cam.room != null ? cam.room.abstractRoom.name : null);
            j.Key("at").Open('[').Val(cam.pos.x).Val(cam.pos.y).Close(']');
            if (Puppet.On)
            {
                j.Key("unseen").Open('[');
                foreach (string s in Puppet.Unseen(cam)) j.Val(s);
                j.Close(']');
            }
            j.Put("jpg", Convert.ToBase64String(ImageConversion.EncodeToJPG(_read, quality)));
            return j.Close('}').ToString();
        }
    }
}
