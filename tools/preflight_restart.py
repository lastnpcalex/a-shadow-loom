"""Prove a restart will stand up, without touching the running Loom.

Copies the live database with SQLite's backup API, boots the current checkout
against that copy on a random loopback port (HTTPS, real certs), exercises the
routes a browser reload depends on, then tears everything down.

The live Main/Admin processes and the live database are never opened for
writing: the source file is read-only and the child gets LOOM_DB pointing at
the temporary copy. Nothing here can change production state.

    C:\\Python314\\python.exe tools/preflight_restart.py
    C:\\Python314\\python.exe tools/preflight_restart.py --db "C:\\LOOM-DB\\x.db" --keep

Exit code 0 means every check passed; 1 names the failed checks. Every run is
bounded: a hanging child is killed after --timeout seconds.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESERVED_PORTS = {3000, 3002}


def newest_live_database() -> Path | None:
    folder = Path(r"C:\LOOM-DB")
    if not folder.is_dir():
        return None
    candidates = [p for p in folder.glob("*.db") if p.is_file()]
    return max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None


def copy_database(source: Path, target: Path) -> float:
    """Consistent snapshot via the backup API; the source stays read-only."""
    started = time.perf_counter()
    origin = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    destination = sqlite3.connect(str(target))
    try:
        origin.backup(destination)
    finally:
        destination.close()
        origin.close()
    return time.perf_counter() - started


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    if port in RESERVED_PORTS or port < 1024:
        return free_port()
    return port


def start_child(database: Path, port: int, certificate: Path, key: Path, log_path: Path):
    environment = {
        **os.environ,
        "LOOM_PORT": str(port),
        "LOOM_DB": str(database),
        "LOOM_SSL_CERT": str(certificate),
        "LOOM_SSL_KEY": str(key),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    }
    creation = 0
    if os.name == "nt":
        creation = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    with open(log_path, "wb") as log:
        return subprocess.Popen([sys.executable, str(ROOT / "server.py")],
                                cwd=str(ROOT), env=environment,
                                stdout=log, stderr=subprocess.STDOUT,
                                creationflags=creation)


def stop_child(process) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                       capture_output=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="database to copy (default: newest in C:\\LOOM-DB)")
    parser.add_argument("--timeout", type=float, default=180.0, help="seconds to wait for health")
    parser.add_argument("--keep", action="store_true", help="keep the temporary database and log")
    args = parser.parse_args()

    source = Path(args.db) if args.db else newest_live_database()
    if not source or not source.is_file():
        print(f"PREFLIGHT FAILED: no database to copy ({source})")
        return 1
    certificate = ROOT / "certs" / "cert.pem"
    key = ROOT / "certs" / "key.pem"
    if not certificate.is_file() or not key.is_file():
        print(f"PREFLIGHT FAILED: missing certificate files under {ROOT / 'certs'}")
        return 1

    workdir = Path(tempfile.mkdtemp(prefix="loom-preflight-"))
    database = workdir / "preflight.db"
    log_path = workdir / "server.log"
    port = free_port()
    base = f"https://127.0.0.1:{port}"
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    print(f"source   {source} ({source.stat().st_size / 1e9:.2f} GB)")
    print(f"copy     {database}")
    print(f"port     {port}")

    results: list[tuple[str, bool, str]] = []
    process = None
    try:
        elapsed = copy_database(source, database)
        print(f"copied   {elapsed:.1f}s")

        import httpx

        process = start_child(database, port, certificate, key, log_path)
        started = time.perf_counter()
        while True:
            if process.poll() is not None:
                print("PREFLIGHT FAILED: server exited during startup")
                print(Path(log_path).read_text(encoding="utf-8", errors="replace")[-3000:])
                return 1
            try:
                if httpx.get(f"{base}/api/health", verify=False, timeout=3).status_code == 200:
                    break
            except Exception:
                pass
            if time.perf_counter() - started > args.timeout:
                print(f"PREFLIGHT FAILED: health not ready after {args.timeout:.0f}s")
                print(Path(log_path).read_text(encoding="utf-8", errors="replace")[-3000:])
                return 1
            time.sleep(0.5)
        results.append(("boot /api/health", True, f"{time.perf_counter() - started:.1f}s"))

        client = httpx.Client(base_url=base, verify=False, timeout=60)

        def check(name: str, fn) -> None:
            began = time.perf_counter()
            try:
                detail = fn()
                results.append((name, True, f"{detail} {time.perf_counter() - began:.2f}s"))
            except Exception as exc:
                results.append((name, False, f"{type(exc).__name__}: {exc}"))

        conversations: list[dict] = []

        def load_conversations():
            nonlocal conversations
            response = client.get("/api/conversations")
            response.raise_for_status()
            conversations = response.json()
            return f"{len(conversations)} conversations"

        check("GET /api/conversations", load_conversations)

        def index_page():
            response = client.get("/")
            response.raise_for_status()
            return f"{len(response.content)} bytes"

        check("GET / (shell)", index_page)

        def child_models():
            response = client.get("/api/agent-models")
            response.raise_for_status()
            harnesses = response.json().get("harnesses", {})
            assert harnesses.get("claude"), "no claude models in the live catalog"
            return f"{len(harnesses)} harnesses, {len(harnesses.get('claude', []))} claude names"

        check("GET /api/agent-models", child_models)

        def model_picker():
            response = client.get("/api/model-picker")
            response.raise_for_status()
            return "ok"

        check("GET /api/model-picker", model_picker)

        leaf: dict = {}

        def load_tree():
            assert conversations, "no conversations to open"
            conversation = conversations[0]
            response = client.get(f"/api/conversations/{conversation['id']}/tree")
            response.raise_for_status()
            tree = response.json()
            parents = {node["parent_id"] for node in tree}
            leaves = [node for node in tree if node["id"] not in parents]
            assert leaves, "conversation has no leaf"
            leaf.update(conversation=conversation, node=leaves[0], total=len(tree))
            return f"conversation {conversation['id']}, {len(tree)} nodes"

        check("GET /conversations/{id}/tree", load_tree)

        def branch_window():
            assert leaf, "tree check failed"
            response = client.get(
                f"/api/conversations/{leaf['conversation']['id']}/branch/{leaf['node']['id']}",
                params={"tail": 20})
            response.raise_for_status()
            window = response.json()
            total = int(response.headers.get("X-Loom-Branch-Total", "0"))
            assert window and window[-1]["id"] == leaf["node"]["id"], "window must end at the leaf"
            assert total >= len(window), "branch total smaller than the window"
            return f"{len(window)} of {total} messages"

        check("GET /branch/{leaf}?tail=20", branch_window)

        def websocket_round_trip():
            import asyncio as aio
            import websockets

            async def ping():
                url = f"wss://127.0.0.1:{port}/ws/chat/{leaf['conversation']['id']}?client_instance_id=preflight"
                async with websockets.connect(url, ssl=context, open_timeout=15) as socket_:
                    first = json.loads(await aio.wait_for(socket_.recv(), timeout=20))
                    await socket_.send(json.dumps({"type": "ping"}))
                    for _ in range(4):
                        message = json.loads(await aio.wait_for(socket_.recv(), timeout=20))
                        if message.get("type") in {"pong", "queue_state", "generation_idle"}:
                            return f"first={first.get('type')} saw={message.get('type')}"
                    return f"first={first.get('type')} (no pong)"

            return aio.run(ping())

        check("wss /ws/chat handshake", websocket_round_trip)
    finally:
        if process is not None:
            stop_child(process)

    print()
    failed = 0
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name:<34} {detail}")
        failed += 0 if ok else 1

    if args.keep:
        print(f"\nkept     {workdir}")
    else:
        try:
            database.unlink(missing_ok=True)
            log_path.unlink(missing_ok=True)
            workdir.rmdir()
        except OSError:
            print(f"\ncleanup  left {workdir} in place")

    print(f"\n{'PREFLIGHT PASSED' if not failed else f'PREFLIGHT FAILED ({failed} check(s))'}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
