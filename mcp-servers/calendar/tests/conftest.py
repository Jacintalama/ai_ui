"""Environment these tests need, set before any test module is imported.

`oauth_state` reads its secret at import time and keeps it in module state, so
setting it inside a test file only works if that file happens to be imported
first. Not a real secret.
"""
import os

os.environ.setdefault("OAUTH_STATE_SECRET", "test-secret-for-signing-states")
# A connect finishes only in the browser that started it
# (connect_lock.py). Tests that are not about that turn it off;
# test_signed_connect_state.py turns it on.
os.environ.setdefault("CONNECT_LOCK", "0")
