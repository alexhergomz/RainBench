using System.Collections.Generic;
using System.Globalization;
using System.Text;
using UnityEngine;

namespace RainBench
{
    /// <summary>Minimal JSON writer, since netstandard2.0 has none. Handles the commas.</summary>
    internal sealed class Json
    {
        private readonly StringBuilder _b = new StringBuilder(1 << 16);
        private bool _comma;

        public override string ToString() { return _b.ToString(); }

        private Json Pre() { if (_comma) _b.Append(','); _comma = true; return this; }
        public Json Open(char c) { Pre(); _b.Append(c); _comma = false; return this; }
        public Json Close(char c) { _b.Append(c); _comma = true; return this; }
        public Json Key(string k) { Pre(); Str(k); _b.Append(':'); _comma = false; return this; }
        public Json Raw(string json) { Pre(); _b.Append(json); return this; }

        public Json Val(string s) { Pre(); if (s == null) _b.Append("null"); else Str(s); return this; }
        public Json Val(int v) { Pre(); _b.Append(v); return this; }
        public Json Val(bool v) { Pre(); _b.Append(v ? "true" : "false"); return this; }
        public Json Val(float v)
        {
            Pre();
            if (float.IsNaN(v) || float.IsInfinity(v)) _b.Append('0');
            else _b.Append(v.ToString("0.##", CultureInfo.InvariantCulture));
            return this;
        }
        public Json Val(Vector2 v) { return Open('[').Val(v.x).Val(v.y).Close(']'); }

        public Json Put(string k, string v) { return Key(k).Val(v); }
        public Json Put(string k, int v) { return Key(k).Val(v); }
        public Json Put(string k, bool v) { return Key(k).Val(v); }
        public Json Put(string k, float v) { return Key(k).Val(v); }
        public Json Put(string k, Vector2 v) { return Key(k).Val(v); }
        public Json Put(string k, IEnumerable<string> v)
        {
            Key(k).Open('[');
            foreach (string s in v) Val(s);
            return Close(']');
        }

        private void Str(string s)
        {
            _b.Append('"');
            foreach (char c in s)
            {
                if (c == '"' || c == '\\') _b.Append('\\').Append(c);
                else if (c < 32) _b.Append(' ');
                else _b.Append(c);
            }
            _b.Append('"');
        }
    }
}
