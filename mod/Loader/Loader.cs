using System;
using System.IO;
using System.Reflection;
using BepInEx;
using BepInEx.Logging;
using Mono.Cecil;
using UnityEngine;

namespace RainBench
{
    /// <summary>The real mod. Stop must release every hook and socket that Start made.</summary>
    public interface ICore
    {
        void Start(ManualLogSource log);
        void Stop();
        /// <summary>False while a host is connected. A new build is only loaded after it disconnects.</summary>
        bool CanReload { get; }
    }

    /// <summary>
    /// Permanent plugin that loads the mod from BepInEx/rainbench/RainBenchCore.dll and swaps in a new build when no
    /// host is connected, so that a change in the mod needs no game restart. From RainBot (same author, Apache 2.0).
    /// Mono returns the old assembly for a known name, so every load gets a new name.
    /// </summary>
    [BepInPlugin("rainbench.loader", "RainBench", "0.1.0")]
    public sealed class Loader : BaseUnityPlugin
    {
        private ICore _core;
        private string _path;
        private DateTime _stamp;
        private float _nextCheck;

        public void OnEnable()
        {
            _path = Path.Combine(Path.Combine(Paths.BepInExRootPath, "rainbench"), "RainBenchCore.dll");
            Load();
        }

        private void Load()
        {
            try
            {
                _stamp = File.GetLastWriteTimeUtc(_path);
                Assembly asm;
                using (MemoryStream src = new MemoryStream(File.ReadAllBytes(_path)))
                using (AssemblyDefinition def = AssemblyDefinition.ReadAssembly(src))
                using (MemoryStream dst = new MemoryStream())
                {
                    def.Name.Name = "RainBenchCore-" + DateTime.UtcNow.Ticks;
                    def.Write(dst);
                    asm = Assembly.Load(dst.ToArray());
                }
                ICore core = (ICore)Activator.CreateInstance(asm.GetType("RainBench.Core", true));
                core.Start(Logger);
                _core = core;
                Logger.LogMessage("core loaded, built " + _stamp.ToLocalTime().ToString("HH:mm:ss"));
            }
            catch (Exception e)
            {
                _core = null;
                Logger.LogError("core load failed: " + e);
            }
        }

        private void Unload()
        {
            if (_core == null) return;
            try { _core.Stop(); } catch (Exception e) { Logger.LogError("core stop failed: " + e); }
            _core = null;
        }

        public void Update()
        {
            if (Time.unscaledTime < _nextCheck) return;
            _nextCheck = Time.unscaledTime + 1f;
            DateTime s;
            try { s = File.GetLastWriteTimeUtc(_path); } catch (Exception) { return; }
            if (s != _stamp && (_core == null || _core.CanReload)) { Unload(); Load(); }
        }

        public void OnDisable() { Unload(); }
        public void OnApplicationQuit() { Unload(); }
    }
}
