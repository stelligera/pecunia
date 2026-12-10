"""Child fixtures for the public network-process tests; never packaged or served."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import http.client
import json
import os
import threading
from pecunia import update_network, releases

mode = sys.argv[1]
request = releases._json(Path("request.json").read_bytes())
Path("entered").write_text(str(os.getpid()), encoding="ascii", newline="\n")
if mode == "hold":
    threading.Event().wait()
elif mode == "local":
    port = int(sys.argv[2])
    transport = releases.Transport
    releases.Transport = lambda: transport(lambda host: http.client.HTTPConnection("127.0.0.1", port, timeout=10))
    raise SystemExit(update_network.worker_main())
elif mode == "tls":
    port = int(sys.argv[2])
    transport = releases.Transport
    releases.Transport = lambda: transport(lambda host: http.client.HTTPSConnection("127.0.0.1", port, timeout=10))
    raise SystemExit(update_network.worker_main())
elif mode == "connect":
    http.client.HTTPSConnection.connect = lambda *args: threading.Event().wait()
    raise SystemExit(update_network.worker_main())
elif mode == "resolver":
    import socket
    def held(*args, **kwargs):
        Path("resolver-entered").write_text("entered", encoding="ascii")
        threading.Event().wait()
    socket.getaddrinfo = held
    raise SystemExit(update_network.worker_main())
elif mode == "crash":
    os._exit(7)
else:
    result = {"job": request["job"], "error": None}
    payload = b"synthetic"
    if mode == "wrong-job":
        result["job"] = "0" * 32
    elif mode == "wrong-schema":
        result["extra"] = True
    elif mode == "wrong-type":
        result["error"] = []
    elif mode == "unknown-code":
        result["error"] = "untrusted diagnostic"
    elif mode == "oversized":
        payload = b"x" * (request["limit"] + 1)
    elif mode == "inspect":
        payload = json.dumps({"credential_present": "SYNTHETIC_CREDENTIAL" in os.environ,
                              "modules": sorted(set(sys.modules) & {"pecunia.app", "pecunia.session", "pecunia.storage",
                                                                  "pecunia.profiles", "pecunia.project", "sqlcipher3"})}).encode()
    if mode == "hard-link":
        os.link(Path.cwd().parents[1] / "sentinel", "payload.raw")
    else:
        Path("payload.raw").write_bytes(payload)
    Path("result.json").write_bytes(b"{" if mode == "truncated" else b"x" * 4097 if mode == "large-result"
                                    else json.dumps(result).encode())
