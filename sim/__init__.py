"""Offline coach simulation: Edwin coaches the replay.

Nothing in this package sends a message or writes to prod. Only export_thread.py
touches the database, inside a read-only transaction. See sim/README.md.
"""
