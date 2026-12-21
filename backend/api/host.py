"""Run the local API until a stop request matches this launch."""

import os
import time

from pythia_api.v1 import platform_pb2_grpc as api

from ..adapters.paths import control
from ..adapters.rpc import serve
from ..adapters.runtime import event, read, write
from ..research_engine.engine import Engine
from .platform import Gateway, Platform


def run(engine: Engine, cfg: dict):
    engine.start(cfg["workers"])

    def register(platform, server):
        api.add_PlatformServicer_to_server(platform, server)
        api.add_ProviderGatewayServicer_to_server(Gateway(engine), server)

    server = serve(Platform(engine), register, cfg["port"])
    launch = os.environ["PYPYTHIA_LAUNCH"]
    event("ready")
    write("ready.json", {"launch": launch})
    try:
        while True:
            if control("intent.json").exists() and read("intent.json")["launch"] == launch:
                break
            engine.poll()
            time.sleep(0.1)
    finally:
        engine.draining = True
        server.stop(5).wait()
        event("drained")
