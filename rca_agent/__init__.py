"""Root-cause-analysis agent: a graph-native incident triage system.

The agent answers a question no single document can answer:
"what actually caused this outage?" — by walking the service
dependency graph, correlating deploy history, and verifying in logs.
"""

__version__ = "0.1.0"
