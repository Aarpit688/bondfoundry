"""Every curve route resolves the caller through ActorDep.

ActorDep turns the authenticated id into an Actor row and applies the tenant
binding rules (ADR 004). A route that skips it accepts callers those rules
would refuse, so each curve route must depend on ``get_actor``.
"""

from __future__ import annotations

from bondfoundry.api.routers.curves import router
from bondfoundry.auth.deps import get_actor
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute


def _calls(dependant: Dependant) -> set[object]:
    found: set[object] = set()
    for dep in dependant.dependencies:
        found.add(dep.call)
        found |= _calls(dep)
    return found


def test_every_curve_route_resolves_the_actor() -> None:
    routes = [r for r in router.routes if isinstance(r, APIRoute)]
    assert routes
    missing = sorted(
        f"{sorted(r.methods)} {r.path}" for r in routes if get_actor not in _calls(r.dependant)
    )
    assert missing == []
