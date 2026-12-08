# Relays stdin/stdout to HOST PORT. Run on Dom0 as an SSH ProxyCommand:
# XCP-ng 8.3 restricts Dom0 sshd forwarding (PermitOpen localhost), which
# rules out ProxyJump to the router. Compatible with Dom0's Python 3.6.
import socket
import sys
import threading

conn = socket.create_connection((sys.argv[1], int(sys.argv[2])))


def upstream():
    while True:
        data = sys.stdin.buffer.read1(65536)
        if not data:
            break
        conn.sendall(data)
    conn.shutdown(socket.SHUT_WR)


threading.Thread(target=upstream, daemon=True).start()
while True:
    data = conn.recv(65536)
    if not data:
        break
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
