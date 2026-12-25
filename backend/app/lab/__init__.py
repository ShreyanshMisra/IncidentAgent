"""The replay lab: test a root cause by running the outage without it.

    patching.py     apply and create unified diffs in memory
    runtime/        the virtual-time simulator (runs in a child process)
    runner.py       start that process, collect results, cache them
    attribution.py  turn "which combinations failed" into verdicts
    experiment.py   one incident: worlds, fidelity check, fixes, receipt
    gate.py         replay a solved incident with a proposed change applied
    sandbox.py      refuse changes that reach past the service's own code
    prove.py        the same idea for any git repository, from the command line
"""
