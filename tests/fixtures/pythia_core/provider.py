"""Test-only capability endpoint in a separate process."""

import os

from backend.adapters.rpc import authenticate, serve
from backend.adapters.runtime import read
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


class Synthetic(api.ProviderServicer):
    def GetCapabilities(self, request, context):
        authenticate(context, "provider.token")
        return pb.Capabilities(
            contract_major=1, features=["extension"], instance=os.environ["PYPYTHIA_INSTANCE"]
        )


if __name__ == "__main__":
    server = serve(
        Synthetic(), api.add_ProviderServicer_to_server, read("settings.json")["extport"]
    )
    server.wait_for_termination()
