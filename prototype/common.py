"""Prototype paths and process-local infrastructure. PROBE_HOME must be private."""

import json
import os
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ["PROBE_HOME"]).resolve()
for key in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "POLARS_MAX_THREADS",
    "ARROW_NUM_THREADS",
):
    os.environ[key] = "1"


def write(name, value):
    p = HOME / name
    tmp = p.with_suffix("." + str(os.getpid()) + ".tmp")
    tmp.write_text(json.dumps(value), encoding="utf8")
    for i in range(50):
        try:
            tmp.replace(p)
            return
        except PermissionError:
            time.sleep(0.01)
    tmp.replace(p)


def read(name):
    return json.loads((HOME / name).read_text(encoding="utf8"))


def event(name, /, **data):
    record = dict(at=time.time(), pid=os.getpid(), event=name, **data)
    with (HOME / f"{os.getpid()}.jsonl").open("a", encoding="utf8") as f:
        print(json.dumps(record), file=f, flush=True)


def connection():
    import psycopg

    return psycopg.connect(
        host="127.0.0.1",
        port=read("settings.json")["pgport"],
        dbname="research",
        user="probe",
        password=(HOME / "db.password").read_text().strip(),
        connect_timeout=3,
        autocommit=True,
    )


def channel(port):
    import grpc

    return grpc.secure_channel(
        "127.0.0.1:" + str(port),
        grpc.ssl_channel_credentials((HOME / "tls.pem").read_bytes()),
        options=(("grpc.enable_retries", 0),),
    )


def serve(handler, port):
    import secrets
    from concurrent.futures import ThreadPoolExecutor

    import grpc

    import probe_pb2
    import probe_pb2_grpc

    token = (HOME / "token").read_text()

    class Rpc(probe_pb2_grpc.ResearchServicer):
        def Call(self, request, context):
            supplied = dict(context.invocation_metadata()).get("authorization", "")
            if not secrets.compare_digest(supplied.encode(), token.encode()):
                context.abort(grpc.StatusCode.UNAUTHENTICATED, "token rejected")
            try:
                return probe_pb2.Snapshot(json=json.dumps(handler(request)))
            except ValueError as exc:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))

    server = grpc.server(ThreadPoolExecutor(max_workers=4), options=(("grpc.so_reuseport", 0),))
    probe_pb2_grpc.add_ResearchServicer_to_server(Rpc(), server)
    creds = grpc.ssl_server_credentials(
        [((HOME / "tls.key").read_bytes(), (HOME / "tls.pem").read_bytes())]
    )
    server.add_secure_port("127.0.0.1:" + str(port), creds)
    server.start()
    return server


def call(
    action="status", run_id="", batches=0, work=0, mode="", *, port=None, token=None, timeout=3
):
    import probe_pb2
    import probe_pb2_grpc

    if token is None:
        token = (HOME / "token").read_text()
    with channel(port or read("settings.json")["port"]) as ch:
        result = probe_pb2_grpc.ResearchStub(ch).Call(
            probe_pb2.Request(action=action, run_id=run_id, batches=batches, work=work, mode=mode),
            timeout=timeout,
            metadata=(("authorization", token),),
        )
        return json.loads(result.json)
