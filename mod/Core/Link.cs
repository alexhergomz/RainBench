using System;
using System.Net;
using System.Net.Sockets;
using System.Text;

namespace RainBench
{
    /// <summary>
    /// Loopback TCP link to the host. One text line in ("step 1 0 0 0 0 8"), one JSON line out, strictly alternating.
    /// Only used from Unity's main thread. Waits are bounded so the window stays responsive.
    /// </summary>
    internal sealed class Link : IDisposable
    {
        private readonly TcpListener _listener;
        private Socket _client;
        private readonly byte[] _buf = new byte[8192];
        private readonly StringBuilder _line = new StringBuilder();

        public Link(int port)
        {
            _listener = new TcpListener(IPAddress.Loopback, port);
            _listener.Server.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.ReuseAddress, true);
            _listener.Start();
        }

        public bool Connected => _client != null;

        /// <summary>The next request, or null if none arrived within waitMs.</summary>
        public string Receive(int waitMs)
        {
            try
            {
                if (_listener.Pending())
                {
                    Drop();                                  // a new host replaces the old one
                    _client = _listener.AcceptSocket();
                    _client.NoDelay = true;
                    _client.SendTimeout = 30000;
                    _line.Length = 0;
                }
                if (_client == null) { System.Threading.Thread.Sleep(Math.Min(waitMs, 20)); return null; }
                string ready = TakeLine();
                if (ready != null) return ready;
                if (!_client.Poll(waitMs * 1000, SelectMode.SelectRead)) return null;
                int n = _client.Receive(_buf);
                if (n == 0) { Drop(); return null; }
                _line.Append(Encoding.UTF8.GetString(_buf, 0, n));
                return TakeLine();
            }
            catch (Exception e)
            {
                Core.Log.LogWarning("link lost: " + e.Message);
                Drop();
                return null;
            }
        }

        private string TakeLine()
        {
            for (int i = 0; i < _line.Length; i++)
                if (_line[i] == '\n')
                {
                    string s = _line.ToString(0, i).Trim();
                    _line.Remove(0, i + 1);
                    return s;
                }
            return null;
        }

        public void Send(string json)
        {
            if (_client == null) return;
            try
            {
                byte[] b = Encoding.UTF8.GetBytes(json + "\n");
                for (int sent = 0; sent < b.Length;) sent += _client.Send(b, sent, b.Length - sent, SocketFlags.None);
            }
            catch (Exception e) { Core.Log.LogWarning("send failed: " + e.Message); Drop(); }
        }

        private void Drop()
        {
            if (_client == null) return;
            try { _client.Close(); } catch (Exception) { }
            _client = null;
        }

        public void Dispose()
        {
            Drop();
            try { _listener.Stop(); } catch (Exception) { }
        }
    }
}
