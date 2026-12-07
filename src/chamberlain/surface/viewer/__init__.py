"""The local viewer: the person's window into the harness and the only place a human confirms.

Loopback only, a random per-launch token, Host and Origin checks, no
third-party assets. Nothing an agent can call reaches an endpoint here: the token lives in
memory and in a user-only file, and the CLI never prints it.
"""
