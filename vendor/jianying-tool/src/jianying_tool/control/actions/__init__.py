"""Verbs that compose the primitives into something a person would ask for.

Each action follows the same shape: assert the precondition, act, then verify
the postcondition. A step that cannot be verified is reported as a failure
rather than assumed to have worked.
"""
