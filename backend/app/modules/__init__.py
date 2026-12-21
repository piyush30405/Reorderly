"""Business modules of the Reorderly modular monolith.

Each module owns its models, schemas, services and routes. Modules talk to each other
through service functions, never by reaching into another module's tables directly.

Phase 1 ships only the ``health`` module. The other packages are empty placeholders that
fix the agreed layout (CLAUDE.md section 4); each gains code in the phase noted in its
docstring.
"""
