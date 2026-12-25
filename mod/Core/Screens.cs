using System;
using System.Collections.Generic;

namespace RainBench
{
    /// <summary>
    /// Leaves the sleep, death and dream screens on request, using their own CONTINUE signal, because
    /// those screens write the night to the save. Also answers start-up notices. Shortened from RainBot's AutoPilot.
    /// </summary>
    internal sealed class Screens
    {
        public bool Advance;
        /// <summary>True while a button press should be reported to the menus: some screens have no button to signal.</summary>
        public bool Press { get; private set; }
        private string _last = "";
        private int _frames;
        private static readonly HashSet<string> HandsOff = new HashSet<string>
        { "MainMenu", "OptionsMenu", "InputOptions", "MultiplayerMenu", "RegionSelect", "RegionsOverviewScreen", "Initialization", "SlugcatSelect" };

        public void Update(ProcessManager m)
        {
            Press = false;
            string id = Core.ProcessName(m);
            if (id != _last) { _last = id; _frames = 0; }
            _frames++;
            if (_frames < 40) return;
            if (m.dialog != null)
            {
                // Never answer a question about save data; everything else is a notice.
                string name = m.dialog.GetType().Name;
                if (_frames % 40 == 0 && name != "DialogConfirm" && name != "DialogBackupSaveInfo") Signal(m.dialog, null, "OK");
                return;
            }
            if (!Advance || HandsOff.Contains(id)) return;
            Menu.Menu menu = m.currentMainLoop as Menu.Menu;
            if (menu == null) return;
            if (_frames % 40 == 0)
            {
                Menu.SimpleButton b = Find(menu, "CONTINUE");
                if (b != null) { if (!b.buttonBehav.greyedOut) Signal(menu, b, "CONTINUE"); return; }
            }
            Press = _frames % 190 < 150;      // hold, then release, for hold-to-continue and edge-triggered screens
        }

        private static void Signal(Menu.Menu menu, Menu.MenuObject b, string s)
        {
            Core.Log.LogInfo("screen: " + s + " on " + menu.GetType().Name);
            try { menu.Singal(b, s); } catch (Exception e) { Core.Log.LogWarning(s + " failed: " + e.Message); }
        }

        private static Menu.SimpleButton Find(Menu.Menu menu, string signal)
        {
            foreach (Menu.Page p in menu.pages)
            {
                Menu.SimpleButton b = Find(p, signal);
                if (b != null) return b;
            }
            return null;
        }

        private static Menu.SimpleButton Find(Menu.MenuObject o, string signal)
        {
            Menu.SimpleButton b = o as Menu.SimpleButton;
            if (b != null && b.signalText == signal) return b;
            foreach (Menu.MenuObject c in o.subObjects)
            {
                b = Find(c, signal);
                if (b != null) return b;
            }
            return null;
        }
    }
}
