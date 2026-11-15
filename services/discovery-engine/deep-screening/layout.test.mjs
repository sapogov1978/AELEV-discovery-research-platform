import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("./", import.meta.url));
const read = (path) => readFileSync(resolve(root, path), "utf8");

test("retired implementation cannot be selected or built from the service", () => {
  for (const path of [
    "config/egress-grant.json.example",
    "classifier-runtime/model.lock.json",
    "classifier-runtime/Dockerfile",
    "src/deep_screening/screening.py",
    "compose.legacy-research.yml",
  ]) {
    assert.equal(existsSync(resolve(root, path)), false);
  }
});

test("durable owner pipeline is self-contained and visible", () => {
  for (const path of [
    "Dockerfile",
    "compose.yml",
    "alembic/versions/20261028_0001_owned_pipeline.py",
    "alembic/versions/20261028_0002_invalid_event_quarantine.py",
    "src/deep_screening/api.py",
    "src/deep_screening/consumer.py",
    "src/deep_screening/worker.py",
    "src/deep_screening/publisher.py",
    "src/deep_screening/research.py",
    "src/deep_screening/storage.py",
    "ui/Dockerfile",
    "ui/package.json",
    "ui/src/App.tsx",
  ]) {
    assert.equal(existsSync(resolve(root, path)), true);
  }
  const compose = read("compose.yml");
  assert.equal(compose.includes("aelev_discovery_engine_deep_screening_api"), true);
  assert.equal(compose.includes("aelev_discovery_engine_deep_screening_ui"), true);
  assert.equal(compose.includes("deep-screening-status-publisher"), true);
  assert.equal(compose.includes("deep-screening-telemetry-sender"), true);
  assert.equal(compose.includes("deep-screening-status-data"), true);
  assert.equal(compose.includes("deep-screening-telemetry-data"), true);
  assert.equal(compose.includes("deep-screening-database"), true);
  assert.equal(compose.includes("deep-screening-consumer"), true);
  assert.equal(compose.includes("deep-screening-worker"), true);
  assert.equal(compose.includes("deep-screening-outbox"), true);
  assert.equal(read("observability/prometheus.yml").includes("owner_id: deep-screening"), true);
  assert.equal(read("observability/sender.local.json").includes('"journal": "/var/lib/delivery"'), true);
});

test("expert entry point exposes only the opaque provider contract", () => {
  const runtime = read("src/deep_screening/runtime.py");
  for (const retired of ["MiniLMScreener", "create_encoder", "base_screening", "run_stage"]) {
    assert.equal(runtime.includes(retired), false);
  }
  const selection = JSON.parse(read("model-selection.json"));
  assert.deepEqual(selection.task_contract.required_capabilities, ["INFERENCE"]);
  assert.equal(selection.task_contract.task, "SENSOR_SURFACE");
  assert.equal(selection.provider.placement, "OPAQUE");
  assert.equal(selection.provider.implementation_in_repository, false);
  assert.equal(selection.execution.runtime, "OWNER_CONNECTOR");
  assert.equal(selection.execution.shared_with_advance_screening, false);
  assert.equal(existsSync(resolve(root, "compute-module")), false);
});

test("active dependencies do not include the retired ML stack", () => {
  const manifest = read("pyproject.toml");
  for (const retired of [
    "group.classifier",
    "group.translator",
    "pytorch-cpu",
    "torch =",
    "transformers =",
    "numpy =",
    "safetensors =",
    "base-screening",
  ]) {
    assert.equal(manifest.includes(retired), false);
  }
  assert.equal(manifest.includes('"confluent-kafka==2.11.1"'), true);
  assert.equal(manifest.includes('"alembic==1.16.5"'), true);
  assert.equal(manifest.includes('"SQLAlchemy==2.0.43"'), true);
});
