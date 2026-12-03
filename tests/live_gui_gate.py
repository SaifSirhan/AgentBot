"""Shared opt-in gate for test classes that drive the real desktop.

`RUN_LIVE_GUI_TESTS=1` is the only value that opens it: presence alone does not, so an
environment that exports `RUN_LIVE_GUI_TESTS=0` keeps the legs skipped. The gated classes
raise a PowerShell fixture window, take the foreground, and click or type into it, so on a
busy desktop they fail for reasons that have nothing to do with the code under test
(spec §14 item 16). Import-time evaluation is deliberate: `unittest.skipUnless` reads the
flag when the class body is defined, which is the only point where a class can be skipped
without touching each method.
"""
import os
import unittest

ENV_VAR = "RUN_LIVE_GUI_TESTS"


def live_gui_enabled(environ=None):
    return (os.environ if environ is None else environ).get(ENV_VAR) == "1"


RUN_LIVE_GUI_TESTS = live_gui_enabled()
LIVE_REASON = (
    "drives the real desktop; set RUN_LIVE_GUI_TESTS=1 to run these legs")
skip_live_desktop = unittest.skipUnless(RUN_LIVE_GUI_TESTS, LIVE_REASON)
