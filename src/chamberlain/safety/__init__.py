"""Email safety in one place: what may go out, and the owner's approval (docs/safety.md).

- `policy`: what needs the owner, and what a standing permission covers. Pure.
- `authorise`: the send check, made in the transaction that reserves the write.
- `grants`: the life of a permission: proposed, used, ended. Tools reach it; it approves nothing.
- `approvals`: the owner's answers from the viewer. No tool handler imports it.
"""
