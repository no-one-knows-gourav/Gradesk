"""LangGraph workflows for the four LLM steps (01, 02, 06 fallback, 09).

Each graph is compiled once and invoked by a job handler with a ``GraphDeps``
in the run config (``config["configurable"]["deps"]``). Graph nodes only call
the LLM gateway and pure validators; the job handler persists results, so a
graph never writes marks and AI output never becomes a final mark.
"""
