"""
Pure business rules: plain Python, no database, no HTTP, no FastAPI.

Android analogy: the `domain` module (use cases and models) that both apps
already have. Schemas, repositories and services may import from here;
this package imports nothing from them, so it can never be part of an
import cycle (moving streaks.py here fixed exactly that in Phase 2).
"""
