"""Department server mode: one engine (speech, agents, export checks) for many
workstations on the hospital network, typically a Linux machine with an NVIDIA GPU.

    python -m clinic_sidecar.serve keygen --keys keys.json --name station-04
    python -m clinic_sidecar.serve run --keys keys.json --cert server.crt --key server.key \\
        --host 0.0.0.0 --port 8443 --data-dir /var/lib/clinic-dictation

Each workstation gets its own key; only its SHA-256 hash is stored, so the keys file
is not a secret. On the network the server only runs with TLS; without --cert it binds
to this machine alone. Requests are logged (workstation, route, status, no content) to
access.log in the data folder. Audio, transcripts and records stay on this server.
"""

import argparse
import hashlib
import json
import secrets
import sys
from pathlib import Path

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def load_clients(path: Path) -> dict[str, str]:
    """{sha256 hex: workstation name} from the keys file."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {entry["sha256"]: name for name, entry in data.items()}


def keygen(path: Path, name: str) -> str:
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if name in data:
        raise SystemExit(f"{name!r} already has a key; remove it from {path} first to replace it")
    key = secrets.token_urlsafe(32)
    data[name] = {"sha256": hashlib.sha256(key.encode()).hexdigest()}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return key


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m clinic_sidecar.serve", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(required=True, dest="cmd")
    gen = sub.add_parser("keygen", help="create a key for one workstation (shown once)")
    gen.add_argument("--keys", type=Path, required=True)
    gen.add_argument("--name", required=True, help="workstation name, e.g. station-04")
    run = sub.add_parser("run", help="start the server")
    run.add_argument("--keys", type=Path, required=True)
    run.add_argument("--data-dir", type=Path, required=True)
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8443)
    run.add_argument("--cert", type=Path, help="TLS certificate (PEM), e.g. from the hospital CA")
    run.add_argument("--key", type=Path, help="TLS private key (PEM)")
    args = parser.parse_args(argv)

    if args.cmd == "keygen":
        key = keygen(args.keys, args.name)
        print(f"Key for {args.name} (enter it once in the app; it is not stored here):\n{key}")
        return

    clients = load_clients(args.keys)
    if not clients:
        raise SystemExit(f"No workstation keys in {args.keys}; create one with `keygen` first")
    if bool(args.cert) != bool(args.key):
        raise SystemExit("--cert and --key go together")
    if args.host not in LOOPBACK and not args.cert:
        raise SystemExit("Refusing to listen on the network without TLS: pass --cert and --key")

    import uvicorn

    from clinic_sidecar.main import create_app

    args.data_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(data_dir=args.data_dir, clients=clients, dev=False, watch_parent=False)
    print(f"Serving {len(clients)} workstation(s) on {'https' if args.cert else 'http'}://{args.host}:{args.port}",
          file=sys.stderr)
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        ssl_certfile=str(args.cert) if args.cert else None,
        ssl_keyfile=str(args.key) if args.key else None,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
