"""CORE for process tests that run without module containers: official modules count as READY.

Their pages and CORE API exist only with a READY module (core/module/navigation.py); the
in-process suite gets the same allowance from tests/conftest.py. Production has none.

The ten-minute pause of a recovered queue is off as well: these tests restart CORE and check
what it does next. tests/test_restart_hold.py covers the pause.
"""
import os

from core import restart_hold
from core.module import navigation
from tests.module_menu import with_official_pages

restart_hold.HOLD_SECONDS = 0
_real = navigation.navigation
navigation.module_ready = lambda module_id: True
navigation.navigation = lambda: with_official_pages(_real())

from core.app import app  # noqa: E402  (after the allowance)

if os.getenv("VERTEP_TEST_PROFILE_MODULES") == "1":
    from tests.profile_modules import install

    install(setattr)

__all__ = ["app"]
