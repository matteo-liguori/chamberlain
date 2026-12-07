"""Scheduled runs, the schedule record, reports and update notices.

The runs
track writes `schedules`, `runs` and `user_notes`; attention reads them to raise
events and never the other way round.
"""
