"""Relay [::1]:PORT -> 127.0.0.1:PORT, because `openshell forward` binds IPv4 only and browsers try ::1 first."""
import socket
import sys
import threading

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 3000


def pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
srv.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("::1", PORT))
srv.listen(16)
print("relaying [::1]:%d -> 127.0.0.1:%d" % (PORT, PORT), flush=True)
while True:
    client, _ = srv.accept()
    upstream = socket.create_connection(("127.0.0.1", PORT))
    threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
    threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
