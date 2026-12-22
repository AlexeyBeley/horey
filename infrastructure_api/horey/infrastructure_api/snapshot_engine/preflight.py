"""
The preflight: before a snapshot writes anything, the provider's checks prove access to everything the capture reads.
Any failed required check fails the create (PreflightError) and nothing is created.
"""

import dataclasses
from typing import Any, Sequence

from horey.snapshot_contract.model import PREFLIGHT_FAILED, PreflightCheck, PreflightResult, SnapshotError
from horey.snapshot_contract.sanitize import sanitize_message


@dataclasses.dataclass
class PreflightRun:
    """
    One preflight (horey.snapshot_contract's PreflightContext).
    """

    options: Any
    clock: Any
    baseline: dict[str, Any] | None
    results: dict[str, PreflightResult] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class PreflightReport:
    """
    The outcome of every check, by check id, in run order.
    """

    checks: list[PreflightCheck]
    results: dict[str, PreflightResult]

    @property
    def failures(self) -> list[PreflightCheck]:
        """
        The required checks that failed.

        :return:
        """

        return [check for check in self.checks if check.required and self.results.get(check.id) is not None and self.results[check.id].outcome == PREFLIGHT_FAILED]

    @property
    def status(self) -> str:
        """
        "passed" or "preflight_failed".

        :return:
        """

        return "preflight_failed" if self.failures else "passed"


class PreflightError(SnapshotError):
    """
    The preflight failed: no snapshot was created. One failure is reported with its message as is; several are listed.
    """

    def __init__(self, report: PreflightReport) -> None:
        self.report = report
        failures = report.failures
        if len(failures) == 1:
            message = report.results[failures[0].id].message
        else:
            message = f"{len(failures)} preflight checks failed:\n" + "\n".join(
                f"- [{check.id}] {report.results[check.id].message}" + (f" Fix: {check.fix}" if check.fix else "") for check in failures)
        super().__init__(message)


def run_preflight(checks: Sequence[PreflightCheck], options: Any, clock: Any, baseline: dict[str, Any] | None = None) -> PreflightReport:
    """
    Run the checks in order; raise PreflightError when a required one fails.

    :param checks:
    :param options:
    :param clock:
    :param baseline:
    :return:
    """

    run = PreflightRun(options, clock, baseline)
    for check in checks:
        started = clock.monotonic()
        try:
            result = check.run(run)
        except Exception as error_inst:  # pylint: disable= broad-exception-caught
            result = PreflightResult.failed(sanitize_message(f"{check.title}: {type(error_inst).__name__}: {error_inst}"))
        result.duration_ms = round((clock.monotonic() - started) * 1000)
        run.results[check.id] = result
    report = PreflightReport(list(checks), run.results)
    if report.failures:
        raise PreflightError(report)
    return report
