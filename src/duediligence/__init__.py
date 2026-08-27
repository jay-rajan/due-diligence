"""DueDiligence -- a due-diligence *workflow* over SEC filings.

Deliberately a workflow, not an autonomous agent: the pipeline in workflow.py
decides what happens and in what order. The LLM reasons about evidence that the
workflow hands it. It does not drive the application lifecycle.
"""

__version__ = "0.1.0"
