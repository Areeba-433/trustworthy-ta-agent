"""Settings for the whole test suite."""
import os

# The rate limiter skips its limits while the test suite runs (many logins and
# registrations from one address). Only this environment variable turns that on;
# tests/test_rate_limit.py switches the limits back on to test them.
os.environ.setdefault("TESTING", "true")
