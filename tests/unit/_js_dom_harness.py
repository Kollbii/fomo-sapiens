"""Shared Node.js ES-module fake DOM harness for dashboard JavaScript unit tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = REPO_ROOT / "src" / "web" / "static" / "js" / "dashboard"
HARNESS_MJS_PATH = Path(__file__).resolve().with_name("_js_dom_harness.mjs")

BASE_DOM_PREAMBLE = """
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";

const ROOT = process.env.DASHBOARD_ROOT;
const modUrl = (name) => pathToFileURL(`${ROOT}/${name}`).href;

const {
  FakeClassList,
  FakeStyle,
  FakeNode,
  FakeElement,
  FakeEvent,
  FakeCustomEvent,
  FakeEventSource,
  createMockPlotly,
  createDomEnv,
} = await import(pathToFileURL(process.env.HARNESS_MJS_PATH).href);

const domEnv = createDomEnv();
const {
  store,
  fetchCalls,
  docNode,
  htmlEl,
  bodyEl,
  elementsById,
  byId,
  makeEl,
  eventSources,
  customEvents,
  scrollIntoViewCalls,
  plotlyMock,
  Plotly,
} = domEnv;

let nextFetchImpl = domEnv.defaultFetch;
domEnv.setFetchImpl((url, init) => nextFetchImpl(url, init));
"""


def dom_preamble(extra: str = "") -> str:
    """Return the shared Node ES-module DOM preamble with optional extra JS setup."""
    return f"{BASE_DOM_PREAMBLE}\n{extra}" if extra else BASE_DOM_PREAMBLE


def run_node_scenario(
    preamble: str,
    script_body: str,
    *,
    timeout: int = 20,
    skip_if_missing_node: bool = True,
) -> dict[str, Any]:
    """Execute one Node.js ES-module test scenario against the shared fake DOM harness."""
    node_bin = shutil.which("node")
    if not node_bin:
        if skip_if_missing_node:
            pytest.skip("Node.js binary not found on PATH for JS unit tests")
        pytest.fail("Node.js binary not found on PATH for JS unit tests")

    full_script = BASE_DOM_PREAMBLE + "\n" + preamble + "\n" + script_body
    env = os.environ.copy()
    env["DASHBOARD_ROOT"] = str(DASHBOARD_DIR).replace("\\", "/")
    env["HARNESS_MJS_PATH"] = str(HARNESS_MJS_PATH).replace("\\", "/")
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", full_script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        pytest.fail(
            f"Node ES-module test failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    parsed: dict[str, Any] = json.loads(lines[-1]) if lines else {}
    return parsed
