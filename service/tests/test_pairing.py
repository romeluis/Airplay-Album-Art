from pyatv.auth.hap_srp import SRPAuthHandler
from pyatv.auth import hap_tlv8
from pyatv.protocols.airplay.auth import hap

from airplay_art import pairing


async def test_pin_request_names_the_client():
    """Without this header a HomeView accepts the request but shows no PIN."""
    calls = []

    class Http:
        async def post(self, path, headers=None, body=None):
            calls.append((path, headers.get("X-Apple-Client-Name")))
            tlv = {hap_tlv8.TlvValue.Salt: b"s", hap_tlv8.TlvValue.PublicKey: b"k"}
            return type("Response", (), {"body": hap_tlv8.write_tlv(tlv)})()

    pairing._announce_client_name()
    pairing._announce_client_name()  # idempotent
    await hap.AirPlayHapPairSetupProcedure(Http(), SRPAuthHandler()).start_pairing()
    assert calls == [("/pair-pin-start", "Album Art"), ("/pair-setup", "Album Art")]
    assert "X-Apple-Client-Name" not in hap._AIRPLAY_HEADERS
