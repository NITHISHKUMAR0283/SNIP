import os


def worker_failure_simulation_enabled() -> bool:
    """Return whether workers should fail jobs for a local retry drill."""
    return os.getenv("WORKER_FAILURE_SIMULATION_ENABLED", "false").casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }
