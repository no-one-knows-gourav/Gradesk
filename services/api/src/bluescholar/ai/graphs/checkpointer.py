"""Graph checkpointing policy.

Graph state holds ids and small validated outputs only, and every graph runs
inside an idempotent job that the runner retries from the start, so graphs are
compiled without a checkpointer. If a graph later gains human-in-the-loop
interrupts, compile it with ``langgraph-checkpoint-postgres``'s AsyncPostgresSaver
on the Supabase database (its own tables, outside the BlueScholar schemas).
"""

CHECKPOINTER = None
