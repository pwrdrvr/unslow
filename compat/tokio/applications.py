"""Run the Unix examples with local peers in a disposable Linux guest."""
from contextlib import contextmanager
import argparse
import http.client
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import time

from audit import ARMS, sha
from smoke import check

DATA = b"lighthouse-7812"
HOST = "127.0.0.1"
TIMEOUT = 8


def port(kind=socket.SOCK_STREAM):
    with socket.socket(type=kind) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def address(n):
    return f"{HOST}:{n}"


@contextmanager
def process(binary, *args):
    with subprocess.Popen([binary, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0, start_new_session=True) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if proc.stderr and not proc.stderr.closed:
                check(b"panicked at" not in proc.stderr.read(), "panic in server")


def output(proc, marker):
    deadline, result = time.monotonic() + TIMEOUT, bytearray()
    while marker not in result:
        left = deadline - time.monotonic()
        check(left > 0 and select.select([proc.stdout], [], [], left)[0], f"missing {marker!r}")
        part = os.read(proc.stdout.fileno(), 4096)
        check(part, "early exit")
        result.extend(part)
    return bytes(result)


def client(proc, n):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        check(proc.poll() is None, "server terminated")
        try:
            return socket.create_connection((HOST, n), timeout=TIMEOUT)
        except ConnectionRefusedError:
            time.sleep(.01)
    raise TimeoutError("listener")


def run(binary, *args, data=b""):
    result = subprocess.run([binary, *args], input=data, capture_output=True, timeout=TIMEOUT)
    check(result.returncode == 0 and b"panicked at" not in result.stderr, "program error")
    return result.stdout


def stream_transfer(binary, echo, udp):
    n = port(socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
    with process(echo, address(n)) as peer:
        if udp:
            output(peer, b"Listening on")
        else:
            client(peer, n).close()
        with process(binary, address(n)) as proc:
            proc.stdin.write(DATA)
            output(proc, DATA)
            proc.stdin.close()
            check(proc.wait(timeout=TIMEOUT) == 0, "stream did not stop on EOF")


def chat(binary):
    n = port()
    with process(binary, address(n)) as server, client(server, n) as a, client(server, n) as b:
        with a.makefile("rb") as x, b.makefile("rb") as y:
            for reader in (x, y):
                check(reader.readline().startswith(b"Please enter"), "login")
            a.sendall(b"alice\n")
            b.sendall(b"bob\n")
            # Peer admission races, so accept either join order.
            ready = select.select([a, b], [], [], TIMEOUT)[0]
            check(ready, "join")
            line = (x if a in ready else y).readline()
            check(b"has joined" in line, "join notice")
            a.sendall(DATA + b"\n")
            line = y.readline()
            if b"has joined" in line:
                line = y.readline()
            check(line.rstrip() == b"alice: " + DATA, "chat delivery")


def tiny_http(binary):
    n = port()
    with process(binary, address(n)) as server, client(server, n) as conn:
        for path, expected, body in (("plaintext", 200, b"Hello, World!"),
                                     ("json", 200, b'{"message":"Hello, World!"}'),
                                     ("absent", 404, b"")):
            conn.sendall(f"GET /{path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                check(response.status == expected and response.read() == body, "HTTP response")


def tcp(name, binary):
    n = 6142 if name == "graceful-shutdown" else port()
    args = [] if name == "graceful-shutdown" else [address(n)]
    with process(binary, *args) as server, client(server, n) as conn:
        with conn.makefile("rb") as reader:
            if name in ("echo-tcp", "graceful-shutdown"):
                conn.sendall(DATA + b"\n")
                check(reader.readline() == DATA + b"\n", "echo")
                if name == "graceful-shutdown":
                    server.send_signal(signal.SIGINT)
                    check(reader.readline() == b"server shutting down\n", "notice")
                    check(server.wait(timeout=TIMEOUT) == 0, "server shutdown")
            elif name == "tinydb":
                conn.sendall(b"SET lighthouse 17\nGET lighthouse\n")
                check(b"previous: None" in reader.readline(), "set")
                check(reader.readline() == b"lighthouse = 17\n", "get")
            elif name == "print_each_packet":
                conn.sendall(DATA)
                conn.shutdown(socket.SHUT_WR)
                check(DATA in output(server, b"received FIN"), "packet")
            else:
                raise ValueError(name)


def exercise(name, binary, all_bins):
    if name.startswith("test-"):
        check(run(binary, data=DATA + b"\n") == (DATA + b"\n" if name == "test-cat" else b""),
              "integration helper")
    elif name.startswith("custom-executor"):
        check(b"addr: " in run(binary), "cross-runtime bind")
    elif name == "prewarm-fd-table":
        check(b"pre-warmed successfully" in run(binary), "prewarm")
    elif name == "simple_echo_tcp":
        run(binary)
    elif name == "hello_world":
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((HOST, 6142))
            sock.settimeout(TIMEOUT)
            sock.listen()
            check(b"success=true" in run(binary), "greeting")
            with sock.accept()[0] as conn, conn.makefile("rb") as reader:
                conn.settimeout(TIMEOUT)
                check(reader.readline() == b"hello world\n", "greeting bytes")
    elif name == "chat":
        chat(binary)
    elif name == "tinyhttp":
        tiny_http(binary)
    elif name == "proxy":
        upstream, front = port(), port()
        with process(all_bins["echo-tcp"], address(upstream)) as peer:
            client(peer, upstream).close()
            with process(binary, address(front), address(upstream)) as proxy, client(proxy, front) as conn:
                conn.sendall(DATA + b"\n")
                with conn.makefile("rb") as reader:
                    check(reader.readline() == DATA + b"\n", "proxy")
    elif name in ("connect-tcp", "connect-udp"):
        stream_transfer(binary, all_bins[name.replace("connect", "echo")], name.endswith("udp"))
    elif name in ("echo-udp", "udp-client"):
        n = port(socket.SOCK_DGRAM)
        with process(all_bins["echo-udp"], address(n)) as server:
            output(server, b"Listening on")
            check(DATA in run(all_bins["udp-client"], address(n), data=DATA), "UDP reply")
    elif name == "udp-codec":
        data = run(binary)
        check(data.count(b"[a] recv: PONG") == 4 and b"done!" in data, "UDP codec")
    elif name == "dump":
        with process(binary) as proc:
            output(proc, b"Input CTRL+C")
            time.sleep(.2)
            proc.send_signal(signal.SIGINT)
            check(b"TASK " in output(proc, b"twice within 1 second to exit."), "task dump")
            proc.send_signal(signal.SIGINT)
            check(proc.wait(timeout=TIMEOUT) == 0, "second interrupt")
    else:
        tcp(name, binary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("links", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("run in a disposable Linux guest with free loopback ports 6142 and 8080")
    root = args.links.resolve()
    failures = 0
    with args.out.open("x") as out:
        for arm in ARMS:
            entries = {}
            binaries = {}
            with (root / "links.jsonl").open() as stream:
                for row in map(json.loads, stream):
                    if row["arm"] != arm or row["group"] != "apps":
                        continue
                    name = row["target"]
                    check(name not in entries, "duplicate application")
                    entries[name] = row
                    if row["status"] == "linked":
                        path = root / arm / "apps" / row["kind"] / name
                        check(sha(path) == row["binary_sha256"], "binary digest")
                        binaries[name] = path
            check(len(entries) == 24, "unexpected number of targets")
            for name, row in entries.items():
                if args.only and name not in args.only:
                    continue
                result = dict(arm=arm, kind=row["kind"], target=name)
                if name.startswith("named-pipe"):
                    status = "windows_only"
                elif name not in binaries:
                    status = "compile_error"
                else:
                    try:
                        exercise(name, binaries[name], binaries)
                        status = "passed"
                    except (ValueError, OSError, subprocess.SubprocessError, http.client.HTTPException) as err:
                        failures += 1
                        status = "failed"
                        result.update(error=type(err).__name__)
                        print(arm, name, str(err)[:160], flush=True)
                print(json.dumps(dict(result, status=status), sort_keys=True), file=out, flush=True)
    return int(failures != 0)


if __name__ == "__main__":
    sys.exit(main())
