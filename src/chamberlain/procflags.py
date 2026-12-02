"""Process-creation flags shared by everything that starts a child process."""

import subprocess

NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
"""`creationflags` that keep a console window from flashing up on Windows; 0 elsewhere."""
