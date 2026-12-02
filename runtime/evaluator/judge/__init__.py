"""The judge of ``detect`` runs: rubric, prompts, location check and the tool loop.

The evaluator runs it after the agent phase, as root, with the judge's own proxy key from
``/run/ssebench/judge.json``; see :mod:`judge.grade`. ``calibrate.py`` runs it on the
calibration set.
"""
