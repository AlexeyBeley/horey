"""
MCP tools of horey.github_api. Loaded by horey.mcp, see mcp/README.md.
Repositories are in the organisation set by the configuration owner.
"""

from pathlib import Path
from typing import TYPE_CHECKING, Any

from horey.github_api.github_api import GithubAPI
from horey.github_api.github_api_configuration_policy import GithubAPIConfigurationPolicy

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

WORKFLOW_RUN_FIELDS = ["id", "name", "path", "head_branch", "head_sha", "event", "status", "conclusion",
                       "run_number", "run_attempt", "created_at", "updated_at", "html_url"]
JOB_FIELDS = ["id", "name", "status", "conclusion", "started_at", "completed_at", "runner_name", "html_url"]

MAX_LOG_LINE_LENGTH = 1000


def _cut(lines: list[str]) -> list[str]:
    """
    Cut the long log lines, e.g. minified code or base64.
    """

    return [line if len(line) <= MAX_LOG_LINE_LENGTH else
            f"{line[:MAX_LOG_LINE_LENGTH]}... [cut, {len(line)} characters]" for line in lines]


def _cut_match(match: dict[str, Any]) -> dict[str, Any]:
    """
    Cut the long lines of a GithubAPI.search_log_lines match.
    """

    return {"line_number": match["line_number"], "line": _cut([match["line"]])[0],
            "before": _cut(match["before"]), "after": _cut(match["after"])}


def _absolute_path(file_path: str) -> Path:
    """
    Destination of a download.
    """

    destination = Path(file_path).expanduser()
    if not destination.is_absolute():
        raise ValueError(f"Absolute file path expected: {file_path}")
    return destination


def _pick(src: Any, fields: list[str]) -> dict[str, Any]:
    """
    Selected fields of a dict or an object.
    """

    if isinstance(src, dict):
        return {field: src.get(field) for field in fields}
    return {field: getattr(src, field, None) for field in fields}


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def github_api(configuration_name: str | None) -> GithubAPI:
        return GithubAPI(registry.get_configuration(GithubAPIConfigurationPolicy, configuration_name))

    def owner(configuration_name: str | None = None) -> str:
        return github_api(configuration_name).configuration.owner

    @registry.tool(read_only=True)
    def list_repositories(include_archived: bool = False,
                          configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the repositories of the configured GitHub organisation: name, default branch, visibility, archived."""
        repositories = github_api(configuration_name).init_repositories()
        return [_pick(repository, ["name", "default_branch", "visibility", "archived"])
                for repository in repositories if include_archived or not repository.get("archived")]

    @registry.tool(read_only=True)
    def list_workflows(repo_name: str, configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the GitHub Actions workflows of a repository: id, name, path (the file to pass as workflow_file), state."""
        return [_pick(workflow.dict_src, ["id", "name", "path", "state"])
                for workflow in github_api(configuration_name).get_repository_workflows(repo_name)]

    @registry.tool(read_only=True)
    def list_workflow_runs(repo_name: str, workflow_file: str | None = None, branch_name: str = "",
                           created_after: str = "", limit: int = 20,
                           configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List recent workflow runs of a repository, newest first.
        workflow_file filters by the workflow file, e.g. "build.yml". created_after: ISO time, e.g. "2026-01-01T00:00:00Z".
        """
        runs = github_api(configuration_name).get_workflow_runs(repo_name, action_name=workflow_file or "",
                                                                created_after=created_after, branch_name=branch_name)
        return [_pick(run, WORKFLOW_RUN_FIELDS) for run in runs[:limit]]

    @registry.tool(read_only=True)
    def get_workflow_run(repo_name: str, run_id: int, configuration_name: str | None = None) -> dict[str, Any]:
        """Get the status, conclusion and the jobs of a workflow run."""
        api = github_api(configuration_name)
        run_path = f"repos/{owner(configuration_name)}/{repo_name}/actions/runs/{run_id}"
        run = api.get(run_path)
        jobs = api.get(f"{run_path}/jobs")
        ret = _pick(run, WORKFLOW_RUN_FIELDS)
        ret["jobs"] = [_pick(job, JOB_FIELDS) for job in jobs.get("jobs", [])]
        return ret

    @registry.tool(read_only=True)
    def get_workflow_run_parameters(repo_name: str, run_id: int, job_name: str | None = None,
                                    step_name: str | None = None,
                                    configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Get the input values ("with:") the steps of a workflow run were executed with, parsed from the step logs:
        job, step and its parameters. Skipped steps and steps without inputs are omitted.
        One log request per step: narrow with job_name / step_name (exact names, as shown in the run).
        """
        return github_api(configuration_name).get_workflow_run_step_input_parameters(
            repo_name, run_id, job_name=job_name, step_name=step_name)

    @registry.tool(read_only=True)
    def analyze_workflow_run_failures(repo_name: str, run_id: int, run_attempt: int | None = None,
                                      context_lines: int = 10, max_errors_per_job: int = 10,
                                      configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Start here to find why a workflow run failed. For each failed, cancelled or timed out job: job_id, the failed
        steps and the ##[error] lines of its log with context_lines around them. Without such lines, the log tail.
        errors_count is the total, only the first max_errors_per_job are returned. Empty list: no failed jobs.
        run_attempt: default - the latest. Continue with get_job_log (by line_number) or search_workflow_run_logs.
        """
        ret = []
        for job in github_api(configuration_name).analyze_workflow_run_failures(
                repo_name, run_id, run_attempt=run_attempt, context_lines=context_lines):
            ret.append({**job, "errors_count": len(job["errors"]),
                        "errors": [_cut_match(error) for error in job["errors"][:max_errors_per_job]],
                        "tail": _cut(job["tail"])})
        return ret

    @registry.tool(read_only=True)
    def search_workflow_run_logs(repo_name: str, run_id: int, pattern: str, job_name: str | None = None,
                                 run_attempt: int | None = None, context_lines: int = 0, ignore_case: bool = True,
                                 limit: int = 50, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Search the logs of the jobs of a workflow run with a regular expression, line by line.
        job_name: search only the jobs with this exact name. run_attempt: default - the latest.
        Returns total_matches, the first limit matches (job_id, job_name, line_number, line, before, after) and
        jobs_without_log: the jobs which were not searched - skipped, still running or with an expired log.
        """
        api = github_api(configuration_name)
        jobs = api.get_jobs_of_workflow_run(repo_name, run_id, run_attempt=run_attempt)
        if job_name is not None:
            job_names = sorted({job.name for job in jobs})
            jobs = [job for job in jobs if job.name == job_name]
            if not jobs:
                raise ValueError(f"No job named {job_name!r} in the run {run_id}, available: {job_names}")

        matches: list[dict[str, Any]] = []
        total_matches = 0
        jobs_without_log = []
        for job, log in api.get_jobs_logs(repo_name, jobs):
            if log is None:
                jobs_without_log.append(_pick(job, ["id", "name", "status", "conclusion"]))
                continue
            job_matches = api.search_log_lines(api.split_log_lines(log), pattern, context_lines=context_lines,
                                               ignore_case=ignore_case)
            total_matches += len(job_matches)
            matches += [{"job_id": job.id, "job_name": job.name, **_cut_match(match)}
                        for match in job_matches[:max(0, limit - len(matches))]]
        return {"total_matches": total_matches, "matches": matches, "jobs_without_log": jobs_without_log}

    @registry.tool(read_only=True)
    def get_job_log(repo_name: str, job_id: int, start_line: int | None = None, max_lines: int = 200,
                    configuration_name: str | None = None) -> dict[str, Any]:
        """
        Read the log of a completed workflow job, without the timestamps and the colors.
        Returns max_lines lines starting with start_line (from 1), by default the last max_lines lines.
        job_id: from get_workflow_run or analyze_workflow_run_failures.
        """
        if max_lines < 1 or (start_line is not None and start_line < 1):
            raise ValueError("start_line and max_lines must be positive")
        api = github_api(configuration_name)
        lines = api.split_log_lines(api.get_job_log(repo_name, job_id))
        start = start_line if start_line is not None else max(1, len(lines) - max_lines + 1)
        return {"total_lines": len(lines), "start_line": start,
                "lines": _cut(lines[start - 1:start - 1 + max_lines])}

    @registry.tool(destructive=True)
    def download_job_log(repo_name: str, job_id: int, file_path: str, overwrite: bool = False,
                         configuration_name: str | None = None) -> dict[str, Any]:
        """
        Download the full raw log of a completed workflow job to a text file. The log is not returned.
        file_path: absolute, on the host running the MCP server (inside the container when the server runs in docker).
        Missing directories are created. An existing file is replaced only with overwrite.
        """
        destination = github_api(configuration_name).download_job_log(repo_name, job_id, _absolute_path(file_path),
                                                                      overwrite=overwrite)
        return {"file_path": str(destination), "size_bytes": destination.stat().st_size}

    @registry.tool(destructive=True)
    def download_workflow_run_logs(repo_name: str, run_id: int, file_path: str, run_attempt: int | None = None,
                                   overwrite: bool = False, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Download the logs of all the jobs of a workflow run to a zip file. The logs are not returned.
        file_path: absolute, on the host running the MCP server (inside the container when the server runs in docker).
        Missing directories are created. An existing file is replaced only with overwrite.
        run_attempt: default - the latest.
        """
        destination = github_api(configuration_name).download_workflow_run_logs(
            repo_name, run_id, _absolute_path(file_path), run_attempt=run_attempt, overwrite=overwrite)
        return {"file_path": str(destination), "size_bytes": destination.stat().st_size}

    @registry.tool()
    def trigger_workflow(repo_name: str, workflow_file: str, branch_name: str,
                         inputs: dict[str, str] | None = None, configuration_name: str | None = None) -> str:
        """
        Trigger a workflow_dispatch workflow on a branch and return without waiting.
        workflow_file: the workflow file name, e.g. "build.yml". Find the run with list_workflow_runs.
        """
        parameters: dict[str, Any] = {"inputs": inputs} if inputs else {}
        github_api(configuration_name).trigger_action(f"{owner(configuration_name)}/{repo_name}", workflow_file,
                                                      branch_name, asynchronous=True, parameters=parameters)
        return f"Triggered {workflow_file} on {repo_name}:{branch_name}"

    @registry.tool(read_only=True)
    def get_branch_rules(repo_name: str, branch_name: str,
                         configuration_name: str | None = None) -> list[dict[str, Any]]:
        """Get all the rules active on a branch, from the repository and the organisation rulesets."""
        return github_api(configuration_name).get_branch_rules(repo_name, branch_name)

    @registry.tool(read_only=True)
    def get_branch_required_status_checks(repo_name: str, branch_name: str,
                                          configuration_name: str | None = None) -> list[str]:
        """Get the required status check names enforced by rulesets on a branch."""
        return github_api(configuration_name).get_branch_required_status_checks(repo_name, branch_name)

    @registry.tool(read_only=True)
    def get_repository_direct_teams(repo_name: str, configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the teams with direct access to a repository (not through organisation level access)."""
        return [_pick(team, ["name", "slug", "permission"]) for team in github_api(configuration_name).get_repository_direct_teams(repo_name)]

    @registry.tool(read_only=True)
    def list_repository_runners(repo_name: str, configuration_name: str | None = None) -> list[dict[str, Any]]:
        """List the self-hosted runners of a repository: name, status, busy, labels."""
        return [{"id": runner.get("id"), "name": runner.get("name"), "status": runner.get("status"),
                 "busy": runner.get("busy"), "labels": [label.get("name") for label in runner.get("labels", [])]}
                for runner in github_api(configuration_name).init_repository_self_hosted_runners(repo_name)]
