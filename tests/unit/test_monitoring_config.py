"""Unit tests validating Prometheus & Grafana provisioning files (T-30b, FR-22, FR-23)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml


@pytest.mark.unit
def test_prometheus_config_scrapes_api_metrics() -> None:
    path = Path("docker/prometheus/prometheus.yml")
    assert path.exists(), "docker/prometheus/prometheus.yml missing"
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    scrape_configs = cfg["scrape_configs"]
    api_job = next(j for j in scrape_configs if j["job_name"] == "notifyflow-api")
    assert api_job["metrics_path"] == "/metrics"
    targets = api_job["static_configs"][0]["targets"]
    assert "api:8000" in targets

    workers_job = next(j for j in scrape_configs if j["job_name"] == "notifyflow-workers")
    assert workers_job["metrics_path"] == "/metrics"
    worker_targets = set(workers_job["static_configs"][0]["targets"])
    assert worker_targets == {
        "worker-events:9101",
        "worker-email:9101",
        "worker-sms:9101",
        "worker-push:9101",
        "worker-webhook:9101",
    }


@pytest.mark.unit
def test_grafana_provisioning_and_dashboard_panels() -> None:
    ds_path = Path("docker/grafana/provisioning/datasources/prometheus.yml")
    db_prov_path = Path("docker/grafana/provisioning/dashboards/dashboards.yml")
    dashboard_path = Path("docker/grafana/dashboards/notifyflow.json")

    assert ds_path.exists()
    assert db_prov_path.exists()
    assert dashboard_path.exists()

    ds_cfg = yaml.safe_load(ds_path.read_text(encoding="utf-8"))
    assert ds_cfg["datasources"][0]["url"] == "http://prometheus:9090"

    db_prov = yaml.safe_load(db_prov_path.read_text(encoding="utf-8"))
    assert db_prov["providers"][0]["options"]["path"] == "/var/lib/grafana/dashboards"

    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    titles = {p["title"] for p in dashboard["panels"]}
    assert {
        "Notifications / sec",
        "Delivery Success Rate",
        "p95 Delivery Latency",
        "Queue Latency & DLQ",
        "Provider Requests by Status",
    } <= titles
