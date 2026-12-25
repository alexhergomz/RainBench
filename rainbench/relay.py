"""Connect an MCP client that launches a command (this one) to the server that already runs the game.

python relay.py SOCKET
"""

import socket
import sys
import threading

s = socket.socket(socket.AF_UNIX)
s.connect(sys.argv[1])


def out():
    while data := s.recv(65536):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


threading.Thread(target=out, daemon=True).start()
for line in sys.stdin.buffer:
    s.sendall(line)
