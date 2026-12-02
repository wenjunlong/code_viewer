#!/usr/bin/env python3
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SUPPORTED = {
    "initial-deterministic",
    "initial-model",
    "small-update",
    "constraint-update",
    "page-read",
    "evidence-read",
    "publication",
    "worker-takeover",
    "background-availability",
    "retained-capacity",
}


class NotRunError(RuntimeError):
    pass


def _object(path: Path, name: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NotRunError(f"{name} is unavailable or invalid") from exc
    if not isinstance(value, dict):
        raise NotRunError(f"{name} must be a JSON object")
    return value


def _required_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise NotRunError(f"{name} is required")
    return value.strip()


def _positive_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise NotRunError(f"{name} must be a positive integer")
    return value


class Probe:
    def __init__(
        self, config: dict[str, Any], metadata: dict[str, Any], scenario: str = ""
    ) -> None:
        self.config = config
        self.metadata = metadata
        self.compose_file = Path(
            _required_string(config.get("compose_file"), "compose_file")
        ).resolve()
        if not self.compose_file.is_file():
            raise NotRunError("compose_file does not exist")
        self.project = _required_string(
            config.get("compose_project"), "compose_project"
        )
        self.docker = _required_string(config.get("docker_bin", "docker"), "docker_bin")
        self.base_url = _required_string(config.get("base_url"), "base_url").rstrip("/")
        self.run_index = _positive_integer(
            int(os.environ.get("A_SYSTEM_PERFORMANCE_RUN_INDEX", "1")), "run_index"
        )
        project_value = config.get("project_id")
        scenario_projects = config.get("scenario_project_ids", {})
        if isinstance(scenario_projects, dict) and scenario in scenario_projects:
            projects = scenario_projects[scenario]
            if not isinstance(projects, list) or self.run_index > len(projects):
                raise NotRunError(
                    f"project for {scenario} run {self.run_index} is unavailable"
                )
            project_value = projects[self.run_index - 1]
        self.project_id = _positive_integer(project_value, "project_id")
        self.sequence = _positive_integer(
            config.get("publication_sequence"), "publication_sequence"
        )
        token_path = Path(
            _required_string(config.get("session_token_file"), "session_token_file")
        )
        try:
            self.session_token = token_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise NotRunError("session token file is unavailable") from exc
        if not self.session_token:
            raise NotRunError("session token file is empty")

    def compose(
        self, *args: str, timeout: float = 60
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [
                    self.docker,
                    "compose",
                    "-p",
                    self.project,
                    "-f",
                    str(self.compose_file),
                    *args,
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise NotRunError("Docker Compose is unavailable") from exc

    def _successful_compose(self, *args: str, timeout: float = 60) -> str:
        completed = self.compose(*args, timeout=timeout)
        if completed.returncode != 0:
            raise RuntimeError(
                f"Docker Compose command failed: {completed.stderr[-500:]}"
            )
        return completed.stdout.strip()

    def verify_candidate(self) -> None:
        digest = _required_string(self.metadata.get("build_digest"), "build_digest")
        expected = f"sha256:{digest.removeprefix('sha256:')}"
        for service in ("web", "worker"):
            container_id = self._successful_compose("ps", "-q", service)
            if not container_id:
                raise NotRunError(f"production {service} container is not running")
            try:
                inspected = subprocess.run(
                    [self.docker, "inspect", "--format", "{{.Image}}", container_id],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise NotRunError(
                    f"production {service} container cannot be inspected"
                ) from exc
            if inspected.returncode != 0:
                raise NotRunError(f"production {service} container cannot be inspected")
            if inspected.stdout.strip() != expected:
                raise RuntimeError(
                    f"production {service} does not use the frozen candidate"
                )
        postgres_id = self._successful_compose("ps", "-q", "postgres")
        if not postgres_id:
            raise NotRunError("production PostgreSQL container is not running")

    def request(
        self,
        path: str,
        *,
        bind_sequence: bool = True,
        sequence: int | None = None,
    ) -> tuple[float, int, int, dict[str, Any] | None]:
        headers = {"Cookie": f"a_session={self.session_token}"}
        if bind_sequence:
            headers["X-Publication-Sequence"] = str(
                self.sequence if sequence is None else sequence
            )
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            headers=headers,
        )
        started = time.perf_counter()
        status = 0
        raw = b""
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read()
        except (OSError, TimeoutError):
            status = 0
        elapsed = (time.perf_counter() - started) * 1000
        payload = None
        try:
            decoded = json.loads(raw)
            if isinstance(decoded, dict):
                payload = decoded
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        return elapsed, status, len(raw), payload

    def _csrf_token(self) -> str:
        path = Path(
            _required_string(self.config.get("csrf_token_file"), "csrf_token_file")
        )
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise NotRunError("CSRF token file is unavailable") from exc
        if not value:
            raise NotRunError("CSRF token file is empty")
        return value

    def _post(
        self, path: str, payload: dict[str, Any], *, idempotency_key: str
    ) -> dict[str, Any]:
        csrf = self._csrf_token()
        raw = json.dumps(payload, separators=(",", ":")).encode()
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Cookie": f"a_session={self.session_token}; a_csrf={csrf}",
                "X-CSRF-Token": csrf,
                "Idempotency-Key": idempotency_key,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                response_raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            response_raw = exc.read()
            status = exc.code
        except (OSError, TimeoutError) as exc:
            raise RuntimeError("analysis request failed") from exc
        if status != 202:
            raise RuntimeError(
                f"analysis request returned {status}: {response_raw[-500:].decode(errors='replace')}"
            )
        try:
            decoded = json.loads(response_raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("analysis response is not JSON") from exc
        if not isinstance(decoded, dict) or not isinstance(decoded.get("id"), int):
            raise TypeError("analysis response has no job id")
        return decoded

    def _job(self, job_id: int) -> dict[str, Any]:
        _elapsed, status, _size, payload = self.request(
            f"/api/v1/jobs/{job_id}", bind_sequence=False
        )
        if status != 200 or payload is None:
            raise RuntimeError(f"job {job_id} could not be read")
        return payload

    def _start_analysis(
        self, reason: str, *, generate_core_understanding: bool = False
    ) -> dict[str, Any]:
        return self._post(
            f"/api/v1/projects/{self.project_id}/analyses",
            {
                "reason": reason,
                "branch_key": str(self.config.get("branch_key", "main")),
                "generate_core_understanding": generate_core_understanding,
            },
            idempotency_key=(f"performance-{reason}-{self.run_index}-{time.time_ns()}")[
                :200
            ],
        )

    def _wait_job(
        self,
        job_id: int,
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_seconds
        last: dict[str, Any] = {}
        while time.monotonic() < deadline:
            last = self._job(job_id)
            if last.get("status") in {"succeeded", "failed", "cancelled"}:
                return last
            time.sleep(0.25)
        raise RuntimeError(f"job {job_id} did not complete: {last}")

    def _prepare(self, scenario: str) -> None:
        configured = self.config.get("prepare_commands", {})
        if not isinstance(configured, dict) or scenario not in configured:
            return
        commands = configured[scenario]
        if not isinstance(commands, list) or self.run_index > len(commands):
            raise NotRunError(
                f"prepare command for {scenario} run {self.run_index} is missing"
            )
        command = commands[self.run_index - 1]
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(item, str) and item for item in command)
        ):
            raise NotRunError(f"prepare command for {scenario} is invalid")
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=float(self.config.get("prepare_timeout_seconds", 300)),
            env=os.environ.copy(),
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"prepare command for {scenario} failed: {completed.stderr[-500:]}"
            )

    @staticmethod
    def _bytes(value: str) -> int:
        match = re.fullmatch(r"([0-9.]+)([KMGTP]?i?B)", value.strip())
        if match is None:
            raise ValueError(f"Docker memory value is invalid: {value}")
        factors = {
            "B": 1,
            "kB": 1000,
            "KB": 1000,
            "KiB": 1024,
            "MB": 1000**2,
            "MiB": 1024**2,
            "GB": 1000**3,
            "GiB": 1024**3,
            "TB": 1000**4,
            "TiB": 1024**4,
            "PB": 1000**5,
            "PiB": 1024**5,
        }
        return int(float(match.group(1)) * factors[match.group(2)])

    def _container_resources(self) -> tuple[float, int]:
        container_ids = [
            self._successful_compose("ps", "-q", service)
            for service in ("web", "worker", "postgres")
        ]
        completed = subprocess.run(
            [
                self.docker,
                "stats",
                "--no-stream",
                "--format",
                "{{.CPUPerc}}|{{.MemUsage}}",
                *container_ids,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if completed.returncode != 0:
            raise RuntimeError("container resource samples are unavailable")
        cpu = 0.0
        memory = 0
        for line in completed.stdout.splitlines():
            cpu_value, memory_value = line.split("|", 1)
            cpu += float(cpu_value.strip().removesuffix("%"))
            memory += self._bytes(memory_value.split("/", 1)[0])
        if not completed.stdout.strip():
            raise RuntimeError("container resource sample is empty")
        return cpu, memory

    def deterministic_analysis(self) -> dict[str, Any]:
        self._prepare("initial-deterministic")
        started = time.monotonic()
        job = self._start_analysis("initial-deterministic")
        cpu_peak = 0.0
        memory_peak = 0
        deadline = started + float(self.config.get("analysis_timeout_seconds", 2100))
        result = job
        while time.monotonic() < deadline:
            result = self._job(int(job["id"]))
            cpu, memory = self._container_resources()
            cpu_peak = max(cpu_peak, cpu)
            memory_peak = max(memory_peak, memory)
            if result.get("status") in {"succeeded", "failed", "cancelled"}:
                break
            time.sleep(float(self.config.get("resource_sample_seconds", 1)))
        else:
            raise RuntimeError("deterministic analysis did not finish")
        return {
            "cpu_peak_percent": round(cpu_peak, 6),
            "memory_peak_bytes": memory_peak,
            "errors": 0 if result.get("status") == "succeeded" else 1,
        }

    def model_analysis(self) -> dict[str, Any]:
        job = self._start_analysis(
            "initial-model", generate_core_understanding=True
        )
        result = self._wait_job(
            int(job["id"]),
            timeout_seconds=float(self.config.get("model_timeout_seconds", 900)),
        )
        budget_script = (
            "import json; from a_system.config import get_settings; "
            "s=get_settings(); print(json.dumps({"
            "'max_tasks':s.model_max_tasks,"
            "'max_input_tokens':s.model_max_input_tokens}))"
        )
        budget = json.loads(
            self._successful_compose(
                "exec", "-T", "worker", "python", "-c", budget_script
            )
        )
        aggregate = json.loads(
            self._psql(
                "SELECT json_build_object("
                "'run_count', count(*), "
                "'input_tokens', coalesce(sum(input_tokens), 0), "
                "'unmetered_runs', count(*) FILTER (WHERE input_tokens IS NULL), "
                "'provider_latency_seconds', coalesce(sum(extract(epoch FROM "
                "(finished_at - started_at))) FILTER (WHERE finished_at IS NOT NULL), 0), "
                "'errors', count(*) FILTER (WHERE status <> 'succeeded' OR finished_at IS NULL)) "
                f"FROM core.model_run WHERE job_id = {int(job['id'])}"
            )
        )
        run_count = int(aggregate["run_count"])
        input_tokens = int(aggregate["input_tokens"])
        unmetered_runs = int(aggregate["unmetered_runs"])
        errors = int(aggregate["errors"])
        if result.get("status") != "succeeded" or run_count == 0:
            errors = max(errors, 1)
        within_budget = (
            run_count > 0
            and run_count <= _positive_integer(budget.get("max_tasks"), "model max_tasks")
            and input_tokens
            <= _positive_integer(
                budget.get("max_input_tokens"), "model max_input_tokens"
            )
            and unmetered_runs == 0
        )
        return {
            "within_budget": within_budget,
            "provider_latency_seconds": round(
                float(aggregate["provider_latency_seconds"]), 6
            ),
            "errors": errors,
        }

    def _comparison_project(self, scenario: str) -> int:
        configured = self.config.get("comparison_project_ids", {})
        if not isinstance(configured, dict) or not isinstance(
            configured.get(scenario), list
        ):
            raise NotRunError(f"comparison projects for {scenario} are required")
        projects = configured[scenario]
        if self.run_index > len(projects):
            raise NotRunError(
                f"comparison project for {scenario} run {self.run_index} is unavailable"
            )
        return _positive_integer(projects[self.run_index - 1], "comparison project")

    def _trigger_project(self, project_id: int, reason: str) -> dict[str, Any]:
        original = self.project_id
        self.project_id = project_id
        try:
            return self._start_analysis(reason)
        finally:
            self.project_id = original

    def _semantic_match(self, clean_project_id: int) -> bool:
        sql = f"""
WITH a AS (
  SELECT p.input_id FROM meta.project_state s
  JOIN meta.publication p ON p.id = s.current_publication_id
  WHERE s.project_id = {self.project_id}
), b AS (
  SELECT p.input_id FROM meta.project_state s
  JOIN meta.publication p ON p.id = s.current_publication_id
  WHERE s.project_id = {clean_project_id}
), af AS (
  SELECT o.object_kind, o.stable_key, v.content_hash
  FROM core.input_fact i JOIN core.fact_object o ON o.id = i.object_id
  JOIN core.fact_version v ON v.id = i.fact_version_id
  WHERE i.input_id = (SELECT input_id FROM a)
), bf AS (
  SELECT o.object_kind, o.stable_key, v.content_hash
  FROM core.input_fact i JOIN core.fact_object o ON o.id = i.object_id
  JOIN core.fact_version v ON v.id = i.fact_version_id
  WHERE i.input_id = (SELECT input_id FROM b)
), ar AS (
  SELECT relation_key, content_hash FROM core.fact_relation
  WHERE input_id = (SELECT input_id FROM a)
), br AS (
  SELECT relation_key, content_hash FROM core.fact_relation
  WHERE input_id = (SELECT input_id FROM b)
)
SELECT NOT EXISTS ((SELECT * FROM af EXCEPT SELECT * FROM bf)
                   UNION ALL (SELECT * FROM bf EXCEPT SELECT * FROM af))
   AND NOT EXISTS ((SELECT * FROM ar EXCEPT SELECT * FROM br)
                   UNION ALL (SELECT * FROM br EXCEPT SELECT * FROM ar))
"""
        return self._psql(sql) == "t"

    def _changed_files(self) -> int:
        rows = self._psql(
            f"""
SELECT old.git_tree_oid || '|' || current.git_tree_oid || '|' || repository.local_path
FROM meta.project_state state
JOIN meta.publication publication ON publication.id = state.current_publication_id
JOIN meta.publication base ON base.id = publication.base_publication_id
JOIN core.repository_snapshot current ON current.input_id = publication.input_id
JOIN core.repository_snapshot old ON old.input_id = base.input_id
  AND old.repository_id = current.repository_id
JOIN meta.repository repository ON repository.id = current.repository_id
WHERE state.project_id = {self.project_id}
ORDER BY repository.id
"""
        ).splitlines()
        if not rows:
            raise RuntimeError(
                "updated publication has no repository snapshot comparison"
            )
        changed: set[tuple[str, str]] = set()
        for row in rows:
            old_tree, new_tree, repository = row.split("|", 2)
            output = self._successful_compose(
                "exec",
                "-T",
                "worker",
                "git",
                "-C",
                repository,
                "diff",
                "--name-only",
                old_tree,
                new_tree,
            )
            changed.update((repository, item) for item in output.splitlines() if item)
        return len(changed)

    def _changed_constraints(self) -> int:
        return int(
            self._psql(
                f"""
WITH publications AS (
  SELECT publication.input_id AS new_input, base.input_id AS old_input
  FROM meta.project_state state
  JOIN meta.publication publication ON publication.id = state.current_publication_id
  JOIN meta.publication base ON base.id = publication.base_publication_id
  WHERE state.project_id = {self.project_id}
), old_facts AS (
  SELECT object.stable_key, version.content_hash
  FROM core.input_fact input
  JOIN core.fact_object object ON object.id = input.object_id
  JOIN core.fact_version version ON version.id = input.fact_version_id
  WHERE input.input_id = (SELECT old_input FROM publications)
    AND object.object_kind = 'db_constraint'
), new_facts AS (
  SELECT object.stable_key, version.content_hash
  FROM core.input_fact input
  JOIN core.fact_object object ON object.id = input.object_id
  JOIN core.fact_version version ON version.id = input.fact_version_id
  WHERE input.input_id = (SELECT new_input FROM publications)
    AND object.object_kind = 'db_constraint'
), keys AS (SELECT stable_key FROM old_facts UNION SELECT stable_key FROM new_facts)
SELECT count(*) FROM keys
LEFT JOIN old_facts USING (stable_key)
LEFT JOIN new_facts USING (stable_key)
WHERE old_facts.content_hash IS DISTINCT FROM new_facts.content_hash
"""
            )
        )

    def update_analysis(self, scenario: str) -> dict[str, Any]:
        self._prepare(scenario)
        started = time.perf_counter()
        job = self._start_analysis(scenario)
        result = self._wait_job(
            int(job["id"]),
            timeout_seconds=float(self.config.get("analysis_timeout_seconds", 2100)),
        )
        duration_seconds = time.perf_counter() - started
        clean_project = self._comparison_project(scenario)
        clean_publications = int(
            self._psql(
                "SELECT count(*) FROM meta.project_state "
                f"WHERE project_id = {clean_project} AND current_publication_id IS NOT NULL"
            )
        )
        if clean_publications != 1:
            raise NotRunError(
                f"precomputed clean comparison project for {scenario} is unavailable"
            )
        errors = int(result.get("status") != "succeeded")
        changed_field = (
            {"changed_files": self._changed_files()}
            if scenario == "small-update"
            else {"changed_constraints": self._changed_constraints()}
        )
        return {
            **changed_field,
            "duration_seconds": round(duration_seconds, 6),
            "semantic_match": errors == 0 and self._semantic_match(clean_project),
            "errors": errors,
        }

    def page_read(self) -> dict[str, Any]:
        configured = self.config.get("page_paths")
        if (
            not isinstance(configured, list)
            or not configured
            or not all(
                isinstance(item, str) and item.startswith("/") for item in configured
            )
        ):
            raise NotRunError("page_paths must contain API paths")
        concurrency = _positive_integer(
            self.config.get("read_concurrency", 10), "read_concurrency"
        )
        if concurrency < 10:
            raise NotRunError("read_concurrency must be at least 10")
        request_count = _positive_integer(
            self.config.get("page_request_count", 100), "page_request_count"
        )
        paths = [configured[index % len(configured)] for index in range(request_count)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            samples = list(pool.map(self.request, paths))
        for _elapsed, status, _size, payload in samples:
            if status == 200 and (
                payload is None or payload.get("publication_sequence") != self.sequence
            ):
                raise RuntimeError(
                    "page response is not bound to the requested publication"
                )
        return {
            "concurrency": concurrency,
            "latencies_ms": [round(item[0], 6) for item in samples],
            "statuses": [item[1] for item in samples],
        }

    def evidence_read(self) -> dict[str, Any]:
        evidence_id = _positive_integer(self.config.get("evidence_id"), "evidence_id")
        count = _positive_integer(
            self.config.get("evidence_request_count", 50), "evidence_request_count"
        )
        path = f"/api/v1/projects/{self.project_id}/evidence/{evidence_id}"
        samples = [self.request(path) for _ in range(count)]
        for _elapsed, status, _size, payload in samples:
            if status == 200 and (payload is None or payload.get("id") != evidence_id):
                raise RuntimeError(
                    "evidence response does not match the configured evidence"
                )
        return {
            "latencies_ms": [round(item[0], 6) for item in samples],
            "statuses": [item[1] for item in samples],
            "response_bytes": [item[2] for item in samples],
        }

    def _psql(self, sql: str) -> str:
        return self._successful_compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "--no-psqlrc",
            "-U",
            str(self.config.get("postgres_user", "a_system")),
            "-d",
            str(self.config.get("postgres_database", "a_system")),
            "--tuples-only",
            "--no-align",
            "--set=ON_ERROR_STOP=1",
            "--quiet",
            "-c",
            sql,
        ).strip()

    def publication(self) -> dict[str, Any]:
        self._prepare("publication")
        since = datetime.now(UTC).isoformat()
        job = self._start_analysis("publication")
        result = self._wait_job(
            int(job["id"]),
            timeout_seconds=float(self.config.get("analysis_timeout_seconds", 2100)),
        )
        if result.get("status") != "succeeded":
            raise RuntimeError("publication analysis job did not succeed")
        logs = self._successful_compose(
            "logs", "--no-color", "--since", since, "worker", timeout=60
        )
        events: list[dict[str, Any]] = []
        for line in logs.splitlines():
            start = line.find("{")
            if start < 0:
                continue
            try:
                event = json.loads(line[start:])
            except json.JSONDecodeError:
                continue
            if (
                isinstance(event, dict)
                and event.get("event") == "publication_finished"
                and event.get("job_id") == job["id"]
            ):
                events.append(event)
        if len(events) != 1 or events[0].get("status") != "succeeded":
            raise RuntimeError(
                "successful publication timing event is missing or ambiguous"
            )
        duration = events[0].get("duration_ms")
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or duration < 0
        ):
            raise RuntimeError("publication timing event has no valid duration")
        publication_count = int(
            self._psql(
                f"SELECT count(*) FROM meta.publication WHERE job_id = {int(job['id'])}"
            )
        )
        if publication_count != 1:
            raise RuntimeError("publication job did not create exactly one publication")
        return {"latencies_ms": [round(float(duration), 6)], "rollback_count": 0}

    def background_availability(self) -> dict[str, Any]:
        self._prepare("background-availability")
        paths = self.config.get("background_paths", self.config.get("page_paths"))
        if (
            not isinstance(paths, list)
            or not paths
            or not all(isinstance(item, str) and item.startswith("/") for item in paths)
        ):
            raise NotRunError("background_paths must contain published API paths")
        sample_count = _positive_integer(
            self.config.get("background_request_count", 1000),
            "background_request_count",
        )
        if sample_count < 1000:
            raise NotRunError(
                "background_request_count must be at least 1000 to measure a 0.1% threshold"
            )
        job = self._start_analysis("background-availability")
        statuses: list[int] = []
        sequences: list[int] = []
        mixes: list[bool] = []
        for index in range(sample_count):
            _elapsed, overview_status, _size, overview = self.request(
                f"/api/v1/projects/{self.project_id}/overview",
                bind_sequence=False,
            )
            sequence = (
                overview.get("publication_sequence")
                if isinstance(overview, dict)
                else None
            )
            if overview_status != 200 or not isinstance(sequence, int):
                statuses.append(overview_status)
                sequences.append(0)
                mixes.append(True)
                continue
            _elapsed, status, _size, payload = self.request(
                paths[index % len(paths)], sequence=sequence
            )
            response_sequence = (
                payload.get("publication_sequence")
                if isinstance(payload, dict)
                else None
            )
            statuses.append(status)
            sequences.append(sequence)
            mixes.append(status == 200 and response_sequence != sequence)
        result = self._wait_job(
            int(job["id"]),
            timeout_seconds=float(self.config.get("analysis_timeout_seconds", 2100)),
        )
        if result.get("status") != "succeeded":
            raise RuntimeError("background analysis did not succeed")
        return {
            "statuses": statuses,
            "publication_sequences": sequences,
            "response_version_mixes": mixes,
        }

    def worker_takeover(self) -> dict[str, Any]:
        self._prepare("worker-takeover")
        job = self._start_analysis("worker-takeover")
        deadline = time.monotonic() + float(
            self.config.get("takeover_start_timeout_seconds", 60)
        )
        current = job
        while time.monotonic() < deadline:
            current = self._job(int(job["id"]))
            if current.get("status") == "running":
                break
            if current.get("status") in {"succeeded", "failed", "cancelled"}:
                raise RuntimeError("takeover job finished before Worker termination")
            time.sleep(0.1)
        if current.get("status") != "running":
            raise RuntimeError("takeover job was not claimed by the production Worker")
        killed = self.compose("kill", "-s", "KILL", "worker")
        if killed.returncode != 0:
            raise RuntimeError("production Worker could not be killed")
        started = time.perf_counter()
        restarted = self.compose("up", "-d", "worker", timeout=120)
        if restarted.returncode != 0:
            raise RuntimeError("replacement production Worker could not start")
        status = ""
        recovered_at: float | None = None
        deadline = started + float(self.config.get("takeover_timeout_seconds", 120))
        while time.perf_counter() < deadline:
            status = self._psql(
                "SELECT status || ':' || attempt FROM meta.analysis_job "
                f"WHERE id = {int(job['id'])}"
            )
            if status in {"running:2", "succeeded:2"}:
                recovered_at = time.perf_counter()
                break
            time.sleep(0.5)
        if recovered_at is None:
            raise RuntimeError("replacement Worker did not reclaim the job in time")
        if status != "succeeded:2":
            result = self._wait_job(
                int(job["id"]),
                timeout_seconds=float(self.config.get("analysis_timeout_seconds", 2100)),
            )
            status = f"{result.get('status')}:2"
        if status != "succeeded:2":
            raise RuntimeError(
                "replacement Worker did not successfully complete the reclaimed job"
            )
        publication_count = int(
            self._psql(
                f"SELECT count(*) FROM meta.publication WHERE job_id = {int(job['id'])}"
            )
        )
        if publication_count != 1:
            raise RuntimeError("reclaimed job did not create exactly one publication")
        return {
            "recovery_seconds": round(recovered_at - started, 6),
            "duplicate_publications": max(0, publication_count - 1),
        }

    def retained_capacity(self) -> dict[str, Any]:
        publications = int(
            self._psql(
                "SELECT count(*) FROM meta.publication "
                f"WHERE project_id = {self.project_id}"
            )
        )
        database_bytes = int(self._psql("SELECT pg_database_size(current_database())"))
        artifact_root = _required_string(
            self.config.get("artifact_root", "/var/lib/a-system/artifacts"),
            "artifact_root",
        )
        script = (
            "import os; root=" + repr(artifact_root) + "; "
            "print(sum(os.path.getsize(os.path.join(p,n)) for p,_,fs in os.walk(root) "
            "for n in fs if not os.path.islink(os.path.join(p,n))))"
        )
        artifact_output = self._successful_compose(
            "exec", "-T", "worker", "python", "-c", script
        )
        artifact_bytes = int(artifact_output)
        joern_cache = Path(
            _required_string(self.config.get("joern_cache_path"), "joern_cache_path")
        )
        if not joern_cache.is_absolute() or not Path(artifact_root).is_absolute():
            raise NotRunError("artifact_root and joern_cache_path must be absolute")
        excluded = not joern_cache.is_relative_to(Path(artifact_root))
        return {
            "publications": publications,
            "database_bytes": database_bytes,
            "artifact_bytes": artifact_bytes,
            "joern_cache_excluded": excluded,
        }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect real performance observations from local production Compose"
    )
    parser.add_argument("--scenario", required=True)
    args = parser.parse_args()
    if args.scenario not in SUPPORTED:
        print(
            f"not-run: local probe does not implement {args.scenario}", file=sys.stderr
        )
        return 3
    config_value = os.environ.get("A_SYSTEM_LOCAL_PERFORMANCE_PROBE_CONFIG", "").strip()
    metadata_value = os.environ.get("A_SYSTEM_PERFORMANCE_METADATA_FILE", "").strip()
    if not config_value or not metadata_value:
        print(
            "not-run: local probe config and performance metadata are required",
            file=sys.stderr,
        )
        return 3
    try:
        probe = Probe(
            _object(Path(config_value), "local probe config"),
            _object(Path(metadata_value), "performance metadata"),
            args.scenario,
        )
        probe.verify_candidate()
        if args.scenario == "initial-deterministic":
            result = probe.deterministic_analysis()
        elif args.scenario == "initial-model":
            result = probe.model_analysis()
        elif args.scenario in {"small-update", "constraint-update"}:
            result = probe.update_analysis(args.scenario)
        elif args.scenario == "page-read":
            result = probe.page_read()
        elif args.scenario == "evidence-read":
            result = probe.evidence_read()
        elif args.scenario == "publication":
            result = probe.publication()
        elif args.scenario == "worker-takeover":
            result = probe.worker_takeover()
        elif args.scenario == "background-availability":
            result = probe.background_availability()
        else:
            result = probe.retained_capacity()
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    except NotRunError as exc:
        print(f"not-run: {exc}", file=sys.stderr)
        return 3
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"local performance probe failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
