"""Run the local API until a stop request matches this launch."""

import os
import time
from collections.abc import Callable

from backend.adapters.paths import control
from backend.adapters.rpc import serve
from backend.adapters.runtime import event, read, write
from backend.api.market_access import Markets
from backend.api.platform import Gateway, Platform
from backend.domain.telemetry import Telemetry
from backend.research_engine.contracts import EventHistory
from backend.research_engine.engine import Engine
from backend.research_engine.market_reader import MarketReader
from backend.workers.host import Host
from pythia_api.v1 import market_pb2_grpc
from pythia_api.v1 import platform_pb2_grpc as api


def run(
    engine: Engine,
    host: Host,
    cfg: dict,
    *,
    resources: Callable[[], Telemetry],
    history: EventHistory,
    markets: MarketReader | None = None,
):
    """Serve both authenticated surfaces and drain requests before executor teardown."""
    host.start(cfg["workers"])

    def register(platform, server):
        """Attach both services to the same TLS listener and launch."""
        api.add_PlatformServicer_to_server(platform, server)
        if markets is not None:
            market_pb2_grpc.add_MarketDataServicer_to_server(Markets(markets), server)
        api.add_ProviderGatewayServicer_to_server(
            Gateway(engine, lambda: host.provider.active), server
        )

    server = serve(
        Platform(engine, resources=resources, history=history, markets=markets is not None),
        register,
        cfg["port"],
    )
    launch = os.environ["PYPYTHIA_LAUNCH"]
    event("ready")
    write("ready.json", {"launch": launch})
    try:
        while True:
            if control("intent.json").exists() and read("intent.json")["launch"] == launch:
                break
            host.poll()
            time.sleep(0.1)
    finally:
        engine.draining = True
        server.stop(5).wait()
        event("drained")
