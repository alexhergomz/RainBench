using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using RWCustom;
using UnityEngine;

namespace RainBench
{
    /// <summary>
    /// Writes the game state as JSON. Keys that start with "_" are hidden from players (AI behaviour, what a
    /// creature believes). The host keeps them for grading and never passes them to the model. It also removes entities
    /// that are off the current screen; the full state is needed here because hidden entities are graded too.
    /// </summary>
    internal static class Snapshot
    {
        private const int MaxChunks = 6;
        private static readonly Dictionary<Type, FieldInfo> BehaviorField = new Dictionary<Type, FieldInfo>();

        /// <summary>The state after one tick. `hits` are the damage events of that tick, `map` the geometry of a room just entered.</summary>
        public static void Row(Json j, RainWorldGame game, Player p, int tick, Engine.Input a, bool consumed, List<string> hits, string map)
        {
            Room room = p.room;
            AbstractRoom ar = room != null ? room.abstractRoom : null;
            Vector2 pos = p.mainBodyChunk.pos;
            if (p.inShortcut)
            {
                ShortcutHandler.ShortCutVessel v = p.inShortcutVessel as ShortcutHandler.ShortCutVessel;
                if (p.inShortcutVessel != null && p.inShortcutVessel.room != null) ar = p.inShortcutVessel.room;
                if (v != null) pos = new Vector2(v.pos.x * 20f + 10f, v.pos.y * 20f + 10f);
                room = null;
            }
            if (ar == null) ar = game.world.GetAbstractRoom(p.abstractCreature.pos.room);

            j.Open('{').Put("t", tick).Put("room", ar != null ? ar.name : null).Put("pipe", p.inShortcut);
            j.Key("act").Open('[').Val(a.X).Val(a.Y).Val(a.Jump ? 1 : 0).Val(a.Throw ? 1 : 0).Val(a.Grab ? 1 : 0).Close(']');
            j.Put("ctl", consumed);
            RainCycle rc = game.world.rainCycle;
            j.Key("rain").Open('[').Val(rc.timer).Val(rc.cycleLength).Close(']');
            RoomCamera cam = game.cameras[0];
            if (cam.room != null)
            {
                // The part of a 1400 wide screen visible at 1366x768, whatever the actual window size.
                Vector2 c = cam.room.cameraPositions[Math.Min(cam.currentCameraPosition, cam.room.cameraPositions.Length - 1)];
                j.Key("cam").Open('[').Val(c.x + 17f).Val(c.y + 18f).Val(c.x + 1383f).Val(c.y + 786f).Close(']');
                j.Put("cam_room", cam.room.abstractRoom.name).Put("cam_i", cam.currentCameraPosition);
            }
            if (room != null && room.waterObject != null) j.Put("water", room.FloatWaterLevel(pos));
            HUD.DialogBox talk = cam.hud != null ? cam.hud.dialogBox : null;
            if (talk != null && talk.CurrentMessage != null) j.Put("says", talk.CurrentMessage.text);
            if (room != null && room.regionGate != null)
            {
                // Karma signs over the gate for someone on its left and right. Counted from 0, null for other signs.
                j.Key("gate_needs").Open('[');
                foreach (RegionGate.GateRequirement need in room.regionGate.karmaRequirements)
                {
                    int karma;
                    if (need != null && int.TryParse(need.value, out karma)) j.Val(karma - 1); else j.Val((string)null);
                }
                j.Close(']');
            }
            if (room != null && room.abstractRoom.name == "SB_L01")
                foreach (UpdatableAndDeletable u in room.updateList)
                {
                    VoidSea.VoidSeaScene sea = u as VoidSea.VoidSeaScene;
                    if (sea != null && sea.secondSpace && sea.theEgg != null && sea.playerGhosts != null) j.Put("light", sea.theEgg.pos);
                }
            Self(j, game, p, ar, pos);

            j.Key("ents").Open('[');
            if (room != null)
                foreach (List<PhysicalObject> layer in room.physicalObjects)
                    foreach (PhysicalObject o in layer)
                        if (o != p && o.bodyChunks != null && o.bodyChunks.Length > 0 && o.abstractPhysicalObject != null)
                            Entity(j, o, p, room);
            j.Close(']');
            if (hits.Count > 0) { j.Key("hits").Open('['); foreach (string h in hits) j.Raw(h); j.Close(']'); }
            if (map != null) j.Key("_map").Raw(map);
            j.Close('}');
        }

        private static void Self(Json j, RainWorldGame game, Player p, AbstractRoom ar, Vector2 pos)
        {
            SaveState ss = game.GetStorySession.saveState;
            DeathPersistentSaveData d = ss.deathPersistentSaveData;
            bool pipe = p.inShortcut;
            j.Key("me").Open('{').Put("p", pos).Put("v", pipe ? Vector2.zero : p.mainBodyChunk.vel);
            j.Put("p2", pipe ? pos : p.bodyChunks[1].pos).Put("v2", pipe ? Vector2.zero : p.bodyChunks[1].vel);
            j.Put("alive", !p.dead).Put("stun", p.stun).Put("standing", p.standing).Put("can_jump", p.canJump > 0);
            j.Put("anim", p.animation != null ? p.animation.value : "None").Put("mode", p.bodyMode != null ? p.bodyMode.value : "Default");
            j.Put("air", p.airInLungs).Put("asleep", p.Sleeping).Put("tired", p.exhausted);
            j.Put("food", p.playerState.foodInStomach).Put("quarters", p.playerState.quarterFoodPoints);
            j.Put("food_need", p.slugcatStats.foodToHibernate).Put("food_max", p.slugcatStats.maxFood);
            j.Put("karma", d.karma).Put("karma_cap", d.karmaCap).Put("karma_flower", d.reinforcedKarma);
            if (p.dangerGrasp != null) j.Put("caught", p.dangerGraspTime);          // for the referee only
            if (p.room != null && p.room.shelterDoor != null)
                j.Put("door", p.room.shelterDoor.IsOpening ? 1 : 0).Put("closing", p.room.shelterDoor.IsClosing);     // for the referee only
            j.Put("malnourished", ss.malnourished).Put("shelter", ar != null && ar.shelter).Put("gate", ar != null && ar.gate);
            j.Key("hands").Open('[');
            for (int i = 0; i < 2; i++)
            {
                Creature.Grasp g = p.grasps != null && i < p.grasps.Length ? p.grasps[i] : null;
                if (g == null || g.grabbed == null || g.grabbed.abstractPhysicalObject == null) j.Val((string)null);
                else j.Val(g.grabbed.abstractPhysicalObject.ID.number);
            }
            j.Close(']').Key("held_by").Open('[');
            foreach (Creature.Grasp g in p.grabbedBy)
                if (g.grabber != null) j.Val(g.grabber.abstractCreature.ID.number);
            j.Close(']').Close('}');
        }

        private static void Entity(Json j, PhysicalObject o, Player p, Room room)
        {
            AbstractPhysicalObject apo = o.abstractPhysicalObject;
            Creature c = o as Creature;
            BodyChunk main = c != null && c.mainBodyChunk != null ? c.mainBodyChunk : o.bodyChunks[0];
            j.Open('{').Put("id", apo.ID.number).Put("kind", c != null ? "creature" : "item");
            j.Put("type", c != null ? c.Template.type.value : apo.type.value).Put("p", main.pos).Put("v", main.vel).Put("r", main.rad);
            if (c != null && o.bodyChunks.Length > 1)
            {
                int n = Math.Min(MaxChunks, o.bodyChunks.Length);
                j.Key("body").Open('[');
                for (int i = 0; i < n; i++) j.Val(o.bodyChunks[i * (o.bodyChunks.Length - 1) / (n - 1)].pos);
                j.Close(']');
            }
            IPlayerEdible e = o as IPlayerEdible;
            if (e != null && e.Edible) j.Put("food", e.FoodPoints);
            if (o.grabbedBy.Count > 0 && o.grabbedBy[0].grabber != null)
                j.Put("holder", o.grabbedBy[0].grabber == p ? -1 : o.grabbedBy[0].grabber.abstractCreature.ID.number);
            if (c != null)
            {
                j.Put("dead", c.dead).Put("stun", c.stun > 0);
                Mind(j, c, p, room);
            }
            j.Close('}');
        }

        /// <summary>The creature's own AI state: what it does, whether the slugcat is its prey, and where it believes the
        /// slugcat is.</summary>
        private static void Mind(Json j, Creature c, Player p, Room room)
        {
            AbstractCreatureAI aai = c.abstractCreature.abstractAI;
            ArtificialIntelligence ai = aai != null ? aai.RealAI : null;
            if (ai == null || c.dead) return;
            Type t = ai.GetType();
            FieldInfo f;
            if (!BehaviorField.TryGetValue(t, out f))
            {
                f = t.GetField("behavior", BindingFlags.Public | BindingFlags.Instance);
                BehaviorField[t] = f;
            }
            object b = f != null ? f.GetValue(ai) : null;
            j.Put("_ai", t.Name).Put("_beh", b != null ? b.ToString() : null);
            Tracker.CreatureRepresentation prey = ai.preyTracker != null ? ai.preyTracker.MostAttractivePrey : null;
            j.Put("_prey_me", prey != null && prey.representedCreature == p.abstractCreature);
            if (ai.tracker == null) return;
            Tracker.CreatureRepresentation me = ai.tracker.RepresentationForCreature(p.abstractCreature, false);
            j.Put("_aware", me != null);
            if (me == null) return;
            j.Put("_sees", me.VisualContact);
            WorldCoordinate g = me.BestGuessForPosition();
            if (g.room == room.abstractRoom.index && g.TileDefined) j.Put("_bel", room.MiddleOfTile(g.Tile));
        }

        // -- rooms -----------------------------------------------------------------------------------------------------

        /// <summary>Static geometry of a loaded room. Rows are strings, the first row is the top.</summary>
        public static string Geometry(Room room)
        {
            int w = room.TileWidth, h = room.TileHeight;
            HashSet<IntVector2> worms = new HashSet<IntVector2>();
            foreach (UpdatableAndDeletable u in room.updateList)
            {
                // WormGrass is internal to the game's assembly.
                if (u.GetType().Name != "WormGrass") continue;
                foreach (object q in (IEnumerable)u.GetType().GetField("patches").GetValue(u))
                    foreach (IntVector2 t in (IEnumerable<IntVector2>)q.GetType().GetField("tiles").GetValue(q)) worms.Add(t);
            }
            Json j = new Json();
            j.Open('{').Put("room", room.abstractRoom.name).Put("w", w).Put("h", h).Put("shelter", room.abstractRoom.shelter)
             .Put("gate", room.abstractRoom.gate).Put("gravity", room.gravity);
            j.Key("tiles").Open('[');
            char[] row = new char[w];
            for (int y = h - 1; y >= 0; y--)
            {
                for (int x = 0; x < w; x++)
                {
                    Room.Tile t = room.GetTile(x, y);
                    char c = '.';
                    if (t.Terrain == Room.Tile.TerrainType.Solid) c = '#';
                    else if (t.Terrain == Room.Tile.TerrainType.Slope) c = '/';
                    else if (t.Terrain == Room.Tile.TerrainType.ShortcutEntrance) c = 'O';
                    else if (t.Terrain == Room.Tile.TerrainType.Floor) c = '_';
                    else if (worms.Contains(new IntVector2(x, y))) c = 'w';
                    else if (t.verticalBeam && t.horizontalBeam) c = '+';
                    else if (t.verticalBeam) c = '|';
                    else if (t.horizontalBeam) c = '-';
                    row[x] = c;
                }
                j.Val(new string(row));
            }
            j.Close(']').Key("pipes").Open('[');
            foreach (ShortcutData s in room.shortcuts)
            {
                int[] con = room.abstractRoom.connections;
                AbstractRoom to = s.shortCutType == ShortcutData.Type.RoomExit && s.destNode >= 0 && s.destNode < con.Length && con[s.destNode] >= 0
                    ? room.world.GetAbstractRoom(con[s.destNode]) : null;
                j.Open('{').Put("x", s.StartTile.x).Put("y", s.StartTile.y).Put("type", s.shortCutType.value);
                if (s.shortCutType == ShortcutData.Type.Normal)
                    j.Key("out").Open('[').Val(s.DestTile.x).Val(s.DestTile.y).Close(']');
                j.Put("_to", to != null ? to.name : null).Close('}');
            }
            j.Close(']').Key("cams").Open('[');
            foreach (Vector2 c in room.cameraPositions) j.Val(c);
            return j.Close(']').Close('}').ToString();
        }

        /// <summary>The region graph, for the referee only.</summary>
        public static string Region(World w)
        {
            Json j = new Json();
            j.Open('{').Put("region", w.name).Key("rooms").Open('{');
            foreach (AbstractRoom r in w.abstractRooms)
            {
                if (r == null) continue;
                j.Key(r.name).Open('{').Put("shelter", r.shelter).Put("gate", r.gate).Key("to").Open('[');
                if (r.connections != null)
                    foreach (int c in r.connections)
                    {
                        AbstractRoom o = c >= 0 ? w.GetAbstractRoom(c) : null;
                        if (o != null) j.Val(o.name);
                    }
                j.Close(']').Close('}');
            }
            return j.Close('}').Close('}').ToString();
        }

        /// <summary>Story progress as recorded by the game.</summary>
        public static void Progress(Json j, SaveState ss)
        {
            DeathPersistentSaveData d = ss.deathPersistentSaveData;
            j.Open('{').Put("slugcat", ss.saveStateNumber.value).Put("cycle", ss.cycleNumber).Put("den", ss.denPosition)
             .Put("karma", d.karma).Put("karma_cap", d.karmaCap).Put("deaths", d.deaths).Put("survives", d.survives)
             .Put("food_total", ss.totFood).Put("malnourished", ss.malnourished).Put("mark", d.theMark).Put("glow", ss.theGlow)
             .Put("ascended", d.ascended).Put("met_moon", ss.miscWorldSaveData.EverMetMoon)
             .Put("met_pebbles", ss.miscWorldSaveData.SSaiConversationsHad > 0).Put("gates", d.unlockedGates ?? new List<string>());
            j.Key("echoes").Open('[');
            foreach (KeyValuePair<GhostWorldPresence.GhostID, int> g in d.ghostsTalkedTo) if (g.Value > 1) j.Val(g.Key.value);
            j.Close(']').Close('}');
        }
    }
}
