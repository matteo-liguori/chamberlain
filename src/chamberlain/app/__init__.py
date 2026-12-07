"""Application core: one entry point, the context, and the seams between tracks.

core.py      App.call: validate, tick, handle, decorate, bound, audit
context.py   Context, Result, Handler, Hooks, SourceRouter
services.py  protocols one track offers the others
doubles.py   in-memory stand-ins for those protocols
doctor.py    the doctor handler
wiring.py    assembles the app from the track modules
"""
