"""Runtime adapters for private Text, with no public grant surface.

The platform caller supplies its live authorization resolver. The transport
uses only the private Text route and never falls back to stored CORE Jobs.
The Characters profile grant is not a turn grant.
"""
import time

from .ce5_postgres import TurnLedger
from .text_gateway import CoreTextTransport
from .turn_service import TurnKey, TurnService


def connect_turn_service(*, connect, resolve_live_grant, digest_key, core_origin, module_token, modes=None):
    if not callable(connect) or not callable(resolve_live_grant):
        raise ValueError("database and live turn authorization are required")

    def ledger(key: TurnKey) -> TurnLedger:
        return TurnLedger(connect, brand_id=key.brand_id, character_id=key.character_id,
                          scope=key.scope, require_dispatch=True)

    return TurnService(resolver=resolve_live_grant, ledger_for=ledger,
                       claim=lambda claim: ledger(claim.key).reserve_dispatch(claim),
                       now=lambda: int(time.time()), digest_key=digest_key,
                       mode_for=(lambda key: modes.current(key.brand_id, key.character_id)) if modes else None,
                       transport=CoreTextTransport(origin=core_origin, module_token=module_token, private=True))


def run_private_turn(service, key, *, wait=time.sleep, **turn_inputs):
    """Run one authorized turn; return a reply only after its first commit."""
    from .cognition import CognitionError
    from .store import Conflict, NotFound

    try:
        attempt = service.submit(service.prepare(key, **turn_inputs))
        while attempt.status == "in_flight":
            wait(0.25)
            attempt = service.poll(attempt)
        if attempt.status != "result_ready":
            return None
        return service.commit_reply(attempt)
    except (CognitionError, Conflict, NotFound, ValueError):
        # Known unavailable or fenced transitions are not delivered or retried.
        return None
