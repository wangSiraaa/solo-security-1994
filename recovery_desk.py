#!/usr/bin/env python3
"""Evidence-backed recovery-desk planner.

The existing ``snapshot.py`` custody tool proves that files were captured and
staged without alteration.  This module adds the operational layer: it turns
those evidence bundles into dependency-aware workstation schedules, entitlement
checks, simulation receipts and customer-facing SLA queries.

The planner is deliberately deterministic: one beat is a configured number of
seconds, all intervals are half-open integer ticks, and no wall-clock claim is
made unless a schedule/receipt chain supports it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import snapshot as custody  # noqa: E402


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(path: Path | str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def resolve_path(value: str | Path, base_dir: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base_dir / path


class Clock:
    def __init__(self, spec: dict[str, Any]):
        self.base_at = datetime.fromisoformat(spec["base_at"])
        self.beat_seconds = int(spec.get("beat_seconds", 300))

    def at(self, tick: int) -> datetime:
        return self.base_at + timedelta(seconds=int(tick) * self.beat_seconds)

    def hhmm(self, tick: int) -> str:
        return self.at(tick).strftime("%H:%M")

    def iso(self, tick: int) -> str:
        return self.at(tick).isoformat(timespec="minutes")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_evidence(scenario: dict[str, Any]) -> dict[str, Any]:
    """Verify every snapshot and its staged tree, then check the data gate."""
    base_dir = Path(scenario["_base_dir"])
    store = resolve_path(scenario.get("snapshot_store", ".snapshots"), base_dir)
    evidence: dict[str, Any] = {}

    for key, bundle in scenario.get("evidence", {}).items():
        snapshot_id = bundle["snapshot"]
        value = custody.load(store, snapshot_id)
        checks = custody.verify(value)
        if not all(checks.values()):
            raise RuntimeError(f"snapshot {key} failed verification: {checks}")

        staged_dir = resolve_path(bundle["staged"], base_dir)
        files: dict[str, str] = {}
        for name, expected in value["checksums"].items():
            staged_file = staged_dir / name
            if not staged_file.is_file():
                raise RuntimeError(f"evidence {key} is missing staged file {name}")
            actual = sha256_file(staged_file)
            if actual != expected:
                raise RuntimeError(f"staged file mismatch for {key}/{name}")
            files[name] = actual

        evidence[key] = {
            "snapshot": snapshot_id,
            "label": value["label"],
            "checks": checks,
            "staged": str(staged_dir),
            "files": files,
        }

    gates = evaluate_semantic_gates(scenario, evidence)
    for key, bundle in scenario.get("evidence", {}).items():
        if bundle.get("data_gate"):
            evidence[key]["data_gate"] = gates[bundle["data_gate"]]
    return {"bundles": evidence, "gates": gates}


def evaluate_semantic_gates(
    scenario: dict[str, Any], evidence: dict[str, Any]
) -> dict[str, Any]:
    """Check the real record relationship behind the water -> dispatch edge."""
    gates: dict[str, Any] = {}
    gate_name = "water_pickup_reconciliation"
    water_dir = Path(evidence["water"]["staged"])
    dispatch_dir = Path(evidence["dispatch"]["staged"])

    stock = load_json(water_dir / "stock.json")
    pickups = load_json(dispatch_dir / "pickups.json")

    water_ready = int(stock["water"]["ready"])
    collected_water_units = sum(
        int(row.get("units", 0))
        for row in pickups
        if row.get("item") == "water" and row.get("status") == "collected"
    )
    gates[gate_name] = {
        "gate": gate_name,
        "ok": water_ready >= collected_water_units,
        "water_ready_crates": water_ready,
        "collected_water_units": collected_water_units,
        "shortfall_units": max(0, collected_water_units - water_ready),
        "rule": "collected water pickup units must not exceed ready water stock",
    }
    return gates


def load_drill_receipt(case: dict[str, Any], base_dir: Path) -> dict[str, Any] | None:
    reference = case.get("drill_receipt")
    if not reference:
        return None
    receipt = load_json(resolve_path(reference, base_dir))
    cursor = 0
    for step in receipt.get("steps", []):
        if int(step["start_tick"]) != cursor:
            raise ValueError(f"drill receipt {receipt.get('drill_id')} is not contiguous")
        if int(step["end_tick"]) <= cursor:
            raise ValueError(f"drill receipt {receipt.get('drill_id')} has bad interval")
        cursor = int(step["end_tick"])
    if cursor != int(receipt["actual_release_tick"]):
        raise ValueError("drill receipt final step does not match actual_release_tick")
    return receipt


def intervals_overlap(start: int, end: int, intervals: list[dict[str, Any]]) -> bool:
    return any(start < int(item["end"]) and int(item["start"]) < end for item in intervals)


def resource_candidates(
    resources: list[dict[str, Any]],
    busy: dict[str, list[dict[str, Any]]],
    duration: int,
    earliest: int,
    latest_end: int,
    pin_resource: str | None = None,
) -> list[dict[str, Any]]:
    """Return feasible integer starts for one non-preemptive task block."""
    candidates: list[dict[str, Any]] = []
    resource_order = {item["id"]: index for index, item in enumerate(resources)}

    for resource in resources:
        resource_id = resource["id"]
        if resource.get("kind") != "bench" or resource.get("status", "available") != "available":
            continue
        if pin_resource and resource_id != pin_resource:
            continue

        for start in range(earliest, latest_end - duration + 1):
            end = start + duration
            if not intervals_overlap(start, end, busy.get(resource_id, [])):
                busy_load = sum(
                    int(interval["end"]) - int(interval["start"])
                    for interval in busy.get(resource_id, [])
                )
                candidates.append(
                    {
                        "resource_id": resource_id,
                        "start_tick": start,
                        "end_tick": end,
                        "busy_load_ticks": busy_load,
                        "resource_order": resource_order[resource_id],
                    }
                )
                break  # earliest feasible start on this resource

    candidates.sort(key=lambda item: (item["start_tick"], item["busy_load_ticks"], item["resource_order"]))
    return candidates


def build_step_receipts(
    order_id: str,
    task: dict[str, Any],
    service: dict[str, Any],
    resource_id: str,
    start_tick: int,
    run_seq: list[int],
) -> tuple[list[dict[str, Any]], int]:
    steps: list[dict[str, Any]] = []
    cursor = start_tick
    for operation in service["operations"]:
        duration = int(operation["beats"])
        run_seq[0] += 1
        steps.append(
            {
                "receipt_id": f"RC-{run_seq[0]:04d}",
                "order_id": order_id,
                "task_id": task["id"],
                "service_id": service.get("id", task.get("service")),
                "service_title": service.get("title", task["service"]),
                "operation": operation["name"],
                "operation_title": operation.get("title", operation["name"]),
                "resource_id": resource_id,
                "start_tick": cursor,
                "end_tick": cursor + duration,
                "duration_beats": duration,
                "evidence_snapshot": service.get("evidence"),
                "status": "EXECUTED_IN_SIMULATION",
            }
        )
        cursor += duration
    return steps, cursor


def topological_tasks(order: dict[str, Any]) -> list[dict[str, Any]]:
    tasks = order.get("tasks", [])
    by_id = {task["id"]: task for task in tasks}
    visited: set[str] = set()
    ordered: list[dict[str, Any]] = []

    def visit(task_id: str, stack: list[str]) -> None:
        if task_id in visited:
            return
        if task_id in stack:
            raise ValueError(f"dependency cycle in order {order['id']}: {task_id}")
        stack.append(task_id)
        for dependency in task.get("depends_on", []):
            if dependency not in by_id:
                raise ValueError(f"order {order['id']} references missing task {dependency}")
            visit(dependency, stack)
        stack.pop()
        visited.add(task_id)
        ordered.append(by_id[task_id])

    for task in tasks:
        visit(task["id"], [])
    return ordered


def validate_entitlement(order: dict[str, Any]) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []
    mode = order.get("entitlement")
    if mode == "phased" and not order.get("phased_admitted", False):
        blockers.append(
            {
                "code": "PHASED_CUSTOMER_NOT_ADMITTED",
                "message": f"订单 {order['id']} 未获准分阶段到件，不能使用分阶段先行线",
            }
        )
    if order.get("continuous_required", False) and mode != "reserved":
        blockers.append(
            {
                "code": "CONTINUOUS_WINDOW_REQUIRES_RESERVED",
                "message": f"订单 {order['id']} 要求连续时窗，必须购买留位保障，不能按分阶段发运",
            }
        )
    if mode == "reserved" and not order.get("window"):
        blockers.append(
            {
                "code": "RESERVED_WINDOW_MISSING",
                "message": f"留位订单 {order['id']} 缺少连续窗口定义",
            }
        )
    return blockers


def dependency_audit(order: dict[str, Any], services: dict[str, Any]) -> list[dict[str, Any]]:
    """Enforce hard service dependencies even if a plan omits the edge."""
    blockers: list[dict[str, Any]] = []
    used_services = {task["service"] for task in order.get("tasks", [])}
    task_services = [task["service"] for task in order.get("tasks", [])]
    for task in order.get("tasks", []):
        service = services[task["service"]]
        for required in service.get("requires_services", []):
            if required not in task_services:
                blockers.append(
                    {
                        "code": "DEPENDENCY_MISSING",
                        "task_id": task["id"],
                        "service_id": task["service"],
                        "required_service": required,
                        "message": (
                            f"{service.get('title', task['service'])} 硬依赖 "
                            f"{services[required].get('title', required)}；遗漏该数据依赖时不得发车"
                        ),
                    }
                )
    return blockers


def check_site_equipment(case: dict[str, Any]) -> dict[str, Any]:
    equipment = {}
    for resource in case.get("resources", []):
        if resource.get("kind") == "loading-cabinet":
            equipment[resource["id"]] = {
                "kind": resource["kind"],
                "status": resource.get("status", "available"),
                "reason": resource.get("reason"),
            }
    return equipment


def schedule_phased_order(
    order: dict[str, Any],
    case: dict[str, Any],
    services: dict[str, Any],
    busy: dict[str, list[dict[str, Any]]],
    clock: Clock,
    run_seq: list[int],
) -> dict[str, Any]:
    tasks = topological_tasks(order)
    task_plans: dict[str, dict[str, Any]] = {}
    steps: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    segment_gates: list[dict[str, Any]] = []

    order_window = order.get("window", {"start_tick": 0, "end_tick": 10**9})

    for task in tasks:
        service = services[task["service"]]
        dependencies = task.get("depends_on", [])
        failed_dependency = next(
            (dep for dep in dependencies if dep not in task_plans), None
        )
        if failed_dependency:
            blockers.append(
                {
                    "code": "DEPENDENCY_UNMET",
                    "order_id": order["id"],
                    "task_id": task["id"],
                    "message": f"阶段 {task['id']} 的前置阶段 {failed_dependency} 未成功开起来",
                }
            )
            continue

        predecessor_end = max(
            (task_plans[dep]["end_tick"] for dep in dependencies), default=0
        )
        allowed_window = task.get("allowed_window") or order_window
        duration = sum(int(operation["beats"]) for operation in service["operations"])
        gate_tick = int(task.get("gate_tick", allowed_window["end_tick"]))
        latest_end = min(int(allowed_window["end_tick"]), gate_tick)
        earliest = max(
            int(task.get("earliest_tick", order.get("earliest_tick", 0))),
            predecessor_end,
            int(allowed_window["start_tick"]),
        )

        candidates = resource_candidates(
            case["resources"],
            busy,
            duration,
            earliest,
            latest_end,
            pin_resource=task.get("resource_id", order.get("resource_id")),
        )
        if not candidates:
            blockers.append(
                {
                    "code": "NO_FEASIBLE_PHASE_WINDOW",
                    "order_id": order["id"],
                    "task_id": task["id"],
                    "service_id": task["service"],
                    "needed_beats": duration,
                    "earliest_tick": earliest,
                    "latest_end_tick": latest_end,
                    "window": allowed_window,
                    "message": (
                        f"阶段 {task['id']} 需要 {duration} 拍，但在允许窗口和可用工位中排不进去"
                    ),
                }
            )
            continue

        choice = candidates[0]
        resource_id = choice["resource_id"]
        start_tick = choice["start_tick"]
        end_tick = choice["end_tick"]
        busy.setdefault(resource_id, []).append(
            {
                "start": start_tick,
                "end": end_tick,
                "owner": order["id"],
                "task_id": task["id"],
                "kind": "phased-task",
            }
        )
        task_steps, cursor_end = build_step_receipts(
            order["id"], task, {"id": task["service"], **service}, resource_id, start_tick, run_seq
        )
        steps.extend(task_steps)
        task_plan = {
            "task_id": task["id"],
            "service_id": task["service"],
            "service_title": service.get("title", task["service"]),
            "resource_id": resource_id,
            "start_tick": start_tick,
            "end_tick": end_tick,
            "duration_beats": duration,
            "gate_tick": gate_tick,
            "gate_at": clock.iso(gate_tick),
            "gate_met": end_tick <= gate_tick,
            "start_at": clock.iso(start_tick),
            "end_at": clock.iso(end_tick),
            "steps": [step["receipt_id"] for step in task_steps],
        }
        task_plans[task["id"]] = task_plan
        segment_gates.append(
            {
                "task_id": task["id"],
                "service_id": task["service"],
                "resource_id": resource_id,
                "started_at": clock.iso(start_tick),
                "completed_at": clock.iso(end_tick),
                "gate_at": clock.iso(gate_tick),
                "status": "MET" if task_plan["gate_met"] else "MISSED",
            }
        )

    all_scheduled = len(task_plans) == len(tasks)
    final_end = max((plan["end_tick"] for plan in task_plans.values()), default=0)
    deadline_tick = order.get("deadline_tick")
    deadline_met = deadline_tick is None or final_end <= int(deadline_tick)

    guarantees = []
    if all_scheduled and deadline_met and not blockers:
        guarantees.append(
            {
                "guarantee_id": f"G-{case_id_placeholder(case)}-{order['id']}",
                "order_id": order["id"],
                "mode": "phased",
                "deadline_tick": deadline_tick,
                "deadline_at": clock.iso(deadline_tick) if deadline_tick is not None else None,
                "proven_end_tick": final_end,
                "proven_end_at": clock.iso(final_end),
                "slack_beats": (int(deadline_tick) - final_end) if deadline_tick is not None else None,
                "status": "ISSUED_PHASED_SEGMENTS",
            }
        )

    return {
        "order_id": order["id"],
        "customer": order.get("customer"),
        "emergency_rank": order.get("emergency_rank", 99),
        "entitlement": "phased",
        "phased_admitted": order.get("phased_admitted", False),
        "accepted": all_scheduled and deadline_met and not blockers,
        "status": "ACCEPTED" if all_scheduled and deadline_met and not blockers else "BLOCKED",
        "task_plans": list(task_plans.values()),
        "segment_gates": segment_gates,
        "steps": steps,
        "blockers": blockers,
        "guarantees": guarantees,
        "final_end_tick": final_end,
        "deadline_met": deadline_met,
    }


def case_id_placeholder(case: dict[str, Any]) -> str:
    return str(case.get("id", "CASE")).upper().replace("-", "_")


def schedule_reserved_order(
    order: dict[str, Any],
    case: dict[str, Any],
    services: dict[str, Any],
    busy: dict[str, list[dict[str, Any]]],
    clock: Clock,
    run_seq: list[int],
) -> dict[str, Any]:
    tasks = topological_tasks(order)
    chain_operations: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    total_duration = 0
    for task in tasks:
        service = services[task["service"]]
        for operation in service["operations"]:
            chain_operations.append((task, service, operation))
            total_duration += int(operation["beats"])

    window = order["window"]
    window_start = int(window["start_tick"])
    window_end = int(window["end_tick"])
    deadline_tick = int(order.get("deadline_tick", window_end))
    chain_limit = min(window_end, deadline_tick)
    pin_resource = order.get("resource_id")

    candidates = resource_candidates(
        case["resources"],
        busy,
        total_duration,
        window_start,
        chain_limit,
        pin_resource=pin_resource,
    )

    if not candidates:
        alternative = find_earliest_chain_without_deadline(
            order, case, busy, total_duration, window_start, pin_resource
        )
        blockers = [
            {
                "code": "NO_FEASIBLE_CONTINUOUS_WINDOW",
                "order_id": order["id"],
                "needed_beats": total_duration,
                "window_start_tick": window_start,
                "window_end_tick": window_end,
                "deadline_tick": deadline_tick,
                "alternative_earliest_start_tick": alternative.get("start_tick"),
                "alternative_earliest_end_tick": alternative.get("end_tick"),
                "alternative_completion_at": clock.iso(alternative["end_tick"])
                if alternative
                else None,
                "message": (
                    "合法工位/已售连续窗资源不足；不得把原十点时限再次签发给同一占机链"
                ),
            }
        ]
        return {
            "order_id": order["id"],
            "customer": order.get("customer"),
            "emergency_rank": order.get("emergency_rank", 99),
            "entitlement": "reserved",
            "accepted": False,
            "status": "REJECTED_OR_REQUOTE",
            "task_plans": [],
            "segment_gates": [],
            "steps": [],
            "blockers": blockers,
            "guarantees": [],
            "alternative": alternative,
            "final_end_tick": None,
            "deadline_met": False,
        }

    choice = candidates[0]
    resource_id = choice["resource_id"]
    start_tick = choice["start_tick"]
    chain_end = choice["end_tick"]

    # The reserved contract protects the whole purchased continuous window,
    # even when the actual recovery chain finishes before the window end.
    busy.setdefault(resource_id, []).append(
        {
            "start": start_tick,
            "end": window_end,
            "owner": order["id"],
            "kind": "reserved-exclusive-window",
            "guarantee_id": f"G-{case_id_placeholder(case)}-{order['id']}",
        }
    )

    steps: list[dict[str, Any]] = []
    task_plans: list[dict[str, Any]] = []
    cursor = start_tick
    for task in tasks:
        service = services[task["service"]]
        task_start = cursor
        task_duration = sum(int(op["beats"]) for op in service["operations"])
        task_steps, cursor = build_step_receipts(
            order["id"], task, {"id": task["service"], **service}, resource_id, cursor, run_seq
        )
        steps.extend(task_steps)
        task_end = cursor
        gate_tick = int(task.get("gate_tick", deadline_tick))
        task_plans.append(
            {
                "task_id": task["id"],
                "service_id": task["service"],
                "service_title": service.get("title", task["service"]),
                "resource_id": resource_id,
                "start_tick": task_start,
                "end_tick": task_end,
                "duration_beats": task_duration,
                "gate_tick": gate_tick,
                "gate_at": clock.iso(gate_tick),
                "gate_met": task_end <= gate_tick,
                "start_at": clock.iso(task_start),
                "end_at": clock.iso(task_end),
                "steps": [step["receipt_id"] for step in task_steps],
            }
        )

    guarantee = {
        "guarantee_id": f"G-{case_id_placeholder(case)}-{order['id']}",
        "order_id": order["id"],
        "mode": "reserved-continuous",
        "resource_id": resource_id,
        "window_start_tick": window_start,
        "window_end_tick": window_end,
        "deadline_tick": deadline_tick,
        "deadline_at": clock.iso(deadline_tick),
        "chain_start_tick": start_tick,
        "chain_start_at": clock.iso(start_tick),
        "proven_end_tick": chain_end,
        "proven_end_at": clock.iso(chain_end),
        "slack_beats": deadline_tick - chain_end,
        "exclusive_hold_until_tick": window_end,
        "status": "ISSUED_RESERVED_CONTINUOUS",
    }
    return {
        "order_id": order["id"],
        "customer": order.get("customer"),
        "emergency_rank": order.get("emergency_rank", 99),
        "entitlement": "reserved",
        "accepted": True,
        "status": "ACCEPTED_RESERVED",
        "task_plans": task_plans,
        "segment_gates": [
            {
                "task_id": plan["task_id"],
                "service_id": plan["service_id"],
                "resource_id": resource_id,
                "started_at": plan["start_at"],
                "completed_at": plan["end_at"],
                "gate_at": clock.iso(plan["gate_tick"]),
                "status": "MET" if plan["gate_met"] else "MISSED",
            }
            for plan in task_plans
        ],
        "steps": steps,
        "blockers": [],
        "guarantees": [guarantee],
        "final_end_tick": chain_end,
        "deadline_met": chain_end <= deadline_tick,
        "alternative": None,
    }


def find_earliest_chain_without_deadline(
    order: dict[str, Any],
    case: dict[str, Any],
    busy: dict[str, list[dict[str, Any]]],
    total_duration: int,
    window_start: int,
    pin_resource: str | None,
) -> dict[str, Any] | None:
    """Quote the earliest physically feasible completion after current holds."""
    best = None
    for resource in case["resources"]:
        resource_id = resource["id"]
        if resource.get("kind") != "bench" or resource.get("status", "available") != "available":
            continue
        if pin_resource and resource_id != pin_resource:
            continue
        for start in range(window_start, window_start + 10000):
            end = start + total_duration
            if not intervals_overlap(start, end, busy.get(resource_id, [])):
                candidate = {"resource_id": resource_id, "start_tick": start, "end_tick": end}
                if best is None or (end, start, resource_id) < (best["end_tick"], best["start_tick"], best["resource_id"]):
                    best = candidate
                break
    return best


def plan_case(
    case: dict[str, Any],
    scenario: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    clock = Clock(scenario["clock"])
    drill = load_drill_receipt(case, Path(scenario["_base_dir"]))

    resources = case.get("resources", [])
    busy: dict[str, list[dict[str, Any]]] = {resource["id"]: [] for resource in resources}
    for occupancy in case.get("fixed_occupancy", []):
        resource_id = occupancy["resource_id"]
        busy.setdefault(resource_id, []).append(
            {
                "start": int(occupancy["start_tick"]),
                "end": int(occupancy["end_tick"]),
                "owner": occupancy.get("owner", occupancy.get("order_id", "FIXED")),
                "kind": occupancy.get("kind", "fixed-occupancy"),
                "legal": occupancy.get("legal", True),
                "receipt_ref": occupancy.get("receipt_ref"),
            }
        )

    equipment = check_site_equipment(case)
    orders = sorted(
        case.get("orders", []),
        key=lambda order: (
            int(order.get("emergency_rank", 99)),
            int(order.get("committed_tick", 0)),
            order["id"],
        ),
    )

    run_seq = [0]
    order_results: list[dict[str, Any]] = []
    all_steps: list[dict[str, Any]] = []
    guarantees: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []

    for order in orders:
        entitlement_blockers = validate_entitlement(order)
        dependency_blockers = dependency_audit(order, scenario["services"])
        if entitlement_blockers or dependency_blockers:
            result = {
                "order_id": order["id"],
                "customer": order.get("customer"),
                "emergency_rank": order.get("emergency_rank", 99),
                "entitlement": order.get("entitlement"),
                "accepted": False,
                "status": "REJECTED_PREFLIGHT",
                "task_plans": [],
                "segment_gates": [],
                "steps": [],
                "blockers": entitlement_blockers + dependency_blockers,
                "guarantees": [],
                "final_end_tick": None,
                "deadline_met": False,
                "alternative": None,
            }
        elif order.get("entitlement") == "reserved":
            result = schedule_reserved_order(
                order, case, scenario["services"], busy, clock, run_seq
            )
        else:
            result = schedule_phased_order(
                order, case, scenario["services"], busy, clock, run_seq
            )

        order_results.append(result)
        all_steps.extend(result.get("steps", []))
        guarantees.extend(result.get("guarantees", []))
        blockers.extend(
            {"case_id": case["id"], **blocker} for blocker in result.get("blockers", [])
        )

    for step in all_steps:
        step["start_at"] = clock.iso(int(step["start_tick"]))
        step["end_at"] = clock.iso(int(step["end_tick"]))

    accepted_count = sum(1 for result in order_results if result["accepted"])
    return {
        "case_id": case["id"],
        "title": case.get("title", case["id"]),
        "clock": scenario["clock"],
        "timezone_base": clock.base_at.isoformat(),
        "drill_receipt": {
            "drill_id": drill["drill_id"],
            "actual_release_tick": drill["actual_release_tick"],
            "actual_release_at": drill["actual_release_at"],
            "steps": len(drill["steps"]),
        }
        if drill
        else None,
        "evidence": {
            key: {"snapshot": value["snapshot"], "label": value["label"], "checks": value["checks"]}
            for key, value in evidence["bundles"].items()
        },
        "semantic_gates": evidence["gates"],
        "equipment": equipment,
        "resources": [
            {
                "id": resource["id"],
                "kind": resource.get("kind"),
                "status": resource.get("status", "available"),
                "reason": resource.get("reason"),
            }
            for resource in resources
        ],
        "fixed_occupancy": case.get("fixed_occupancy", []),
        "orders": order_results,
        "steps": all_steps,
        "guarantees": guarantees,
        "blockers": blockers,
        "accepted_orders": accepted_count,
        "total_orders": len(order_results),
        "outcome": "FEASIBLE" if accepted_count == len(order_results) and not blockers else "BLOCKED_OR_REQUOTED",
    }


def run_scenario(scenario_path: Path | str, case_id: str | None = None) -> dict[str, Any]:
    path = Path(scenario_path).resolve()
    scenario = load_json(path)
    scenario["_base_dir"] = str(path.parent)
    evidence = verify_evidence(scenario)
    cases = scenario["cases"]
    if case_id:
        cases = [case for case in cases if case["id"] == case_id]
        if not cases:
            raise KeyError(f"unknown case: {case_id}")
    results = [plan_case(case, scenario, evidence) for case in cases]
    return {
        "schema": "recovery-desk-run/1",
        "scenario": str(path),
        "scenario_title": scenario.get("title"),
        "clock": scenario["clock"],
        "evidence": evidence,
        "cases": results,
    }


def write_run(run: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    run_id = "RUN-" + hashlib.sha256(canonical(run).encode("utf-8")).hexdigest()[:12]
    run["run_id"] = run_id
    output.write_text(json.dumps(run, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def format_clock_line(run: dict[str, Any]) -> str:
    clock = Clock(run["clock"])
    return f"基准 {clock.iso(0)}；1 拍 = {clock.beat_seconds // 60} 分钟"


def print_demo_report(run: dict[str, Any]) -> None:
    print("=" * 78)
    print("Snapshot Custody × Recovery Desk 演练报告")
    print(format_clock_line(run))
    print("=" * 78)
    for case in run["cases"]:
        print(f"\n● 案件 {case['case_id']}｜{case['title']}")
        print(f"  结果: {case['outcome']}（接受 {case['accepted_orders']}/{case['total_orders']}）")
        for gate_name, gate in case["semantic_gates"].items():
            print(
                f"  数据凭件 {gate_name}: ok={gate['ok']} "
                f"water_ready={gate['water_ready_crates']} "
                f"collected={gate['collected_water_units']}"
            )
        if case["drill_receipt"]:
            drill = case["drill_receipt"]
            print(
                f"  演练回执 {drill['drill_id']}: B1 第 "
                f"{drill['actual_release_tick']} 拍 / {drill['actual_release_at'][11:16]} 腾空"
            )
        for order in case["orders"]:
            print(
                f"  - 订单 {order['order_id']} [{order.get('customer')}] "
                f"模式={order['entitlement']} 状态={order['status']}"
            )
            for plan in order.get("task_plans", []):
                print(
                    f"      {plan['service_id']:<10} {plan['resource_id']} "
                    f"{plan['start_at'][11:16]}→{plan['end_at'][11:16]} "
                    f"({plan['duration_beats']}拍) gate {plan['gate_at'][11:16]} "
                    f"{'MET' if plan['gate_met'] else 'MISSED'}"
                )
            for guarantee in order.get("guarantees", []):
                if guarantee.get("mode") == "reserved-continuous":
                    print(
                        f"      保障 {guarantee['guarantee_id']}: 时限 "
                        f"{guarantee['deadline_at'][11:16]}，实证完成 "
                        f"{guarantee['proven_end_at'][11:16]}，余量 "
                        f"{guarantee['slack_beats']} 拍"
                    )
                else:
                    print(f"      保障 {guarantee['guarantee_id']}: 分阶段已发段")
            for blocker in order.get("blockers", []):
                print(f"      ✗ {blocker['code']}: {blocker['message']}")
                if blocker.get("alternative_completion_at"):
                    print(
                        "        可重新报价最早完成: "
                        f"{blocker['alternative_completion_at']} "
                        f"(tick {blocker.get('alternative_earliest_end_tick')})"
                    )
    print("\n" + "=" * 78)


def query_run(run_path: Path, case_id: str, order_id: str) -> int:
    run = load_json(run_path)
    case = next((item for item in run["cases"] if item["case_id"] == case_id), None)
    if case is None:
        print(f"未找到案件 {case_id}", file=sys.stderr)
        return 2
    order = next((item for item in case["orders"] if item["order_id"] == order_id), None)
    if order is None:
        print(f"案件 {case_id} 中未找到订单 {order_id}", file=sys.stderr)
        return 2

    clock = Clock(run["clock"])
    print(f"订单 {order_id}｜{order.get('customer')}｜案件 {case_id}")
    print(f"合同模式: {order['entitlement']}；执行状态: {order['status']}")
    print("环节时刻与关门核验:")
    for step in order.get("steps", []):
        print(
            f"  {step['start_at'][11:16]}-{step['end_at'][11:16]} "
            f"{step['resource_id']:<4} {step['service_id']:<10} "
            f"{step['operation_title']:<6} {step['receipt_id']} {step['status']}"
        )
    print("阶段门:")
    for gate in order.get("segment_gates", []):
        print(
            f"  {gate['task_id']}: 启动 {gate['started_at'][11:16]}，"
            f"完成 {gate['completed_at'][11:16]}，关门 {gate['gate_at'][11:16]} -> {gate['status']}"
        )
    for guarantee in order.get("guarantees", []):
        print(f"保障凭证: {json.dumps(guarantee, ensure_ascii=False, sort_keys=True)}")
    for blocker in order.get("blockers", []):
        print(f"阻断: {blocker['code']} {blocker['message']}")
    return 0 if order["accepted"] else 1


def self_checks(run: dict[str, Any]) -> None:
    by_case = {case["case_id"]: case for case in run["cases"]}

    def order(case_id: str, order_id: str) -> dict[str, Any]:
        return next(item for item in by_case[case_id]["orders"] if item["order_id"] == order_id)

    def step(order_result: dict[str, Any], service: str, operation: str) -> dict[str, Any]:
        return next(
            step
            for step in order_result["steps"]
            if step["service_id"] == service and step["operation"] == operation
        )

    normal = order("normal-two-lines", "O-NORMAL")
    assert normal["accepted"] is True
    assert step(normal, "water", "media_wait")["start_tick"] == 0
    assert step(normal, "water", "load")["end_tick"] == 6
    assert step(normal, "dispatch", "media_wait")["start_tick"] == 6
    assert step(normal, "dispatch", "load")["end_tick"] == 15
    assert {plan["resource_id"] for plan in normal["task_plans"]} == {"B1", "B2"}

    missing = order("missing-water-dependency", "O-MISSING-DISPATCH")
    assert missing["accepted"] is False
    assert any(blocker["code"] == "DEPENDENCY_MISSING" for blocker in missing["blockers"])
    assert by_case["missing-water-dependency"]["equipment"]["CAB-LOAD"]["status"] == "available"

    conflict = order("resource-conflict", "O-CONFLICT-NEW")
    assert conflict["accepted"] is False
    assert any(blocker["code"] == "NO_FEASIBLE_CONTINUOUS_WINDOW" for blocker in conflict["blockers"])
    assert conflict["blockers"][0]["alternative_earliest_end_tick"] == 39
    assert not conflict["guarantees"]

    no_lend = order("reserved-no-lending", "O-LEND-PHASED")
    assert no_lend["accepted"] is False
    assert any(blocker["code"] == "NO_FEASIBLE_PHASE_WINDOW" for blocker in no_lend["blockers"])
    reserved = order("reserved-no-lending", "O-RESERVED-HOLDER")
    assert reserved["accepted"] is True
    assert reserved["guarantees"][0]["exclusive_hold_until_tick"] == 24

    carrier = order("carrier-station-ok", "O-CARRIER-CONT")
    assert carrier["accepted"] is True
    assert step(carrier, "water", "media_wait")["start_tick"] == 8
    assert step(carrier, "water", "load")["end_tick"] == 14
    assert step(carrier, "dispatch", "media_wait")["start_tick"] == 14
    assert step(carrier, "dispatch", "load")["end_tick"] == 23
    assert step(carrier, "water", "media_wait")["resource_id"] == "B1"

    station = order("carrier-station-ok", "O-STATION-PHASED")
    assert station["accepted"] is True
    assert step(station, "water", "media_wait")["start_tick"] == 0
    assert step(station, "water", "load")["end_tick"] == 6
    assert step(station, "dispatch", "media_wait")["start_tick"] == 24
    assert step(station, "dispatch", "load")["end_tick"] == 33

    contended_carrier = order("carrier-station-contention", "O-CARRIER-CONT")
    assert contended_carrier["accepted"] is True
    contended_station = order("carrier-station-contention", "O-STATION-PHASED")
    assert contended_station["accepted"] is False
    assert any(blocker["code"] == "NO_FEASIBLE_PHASE_WINDOW" for blocker in contended_station["blockers"])

    entitlement = by_case["entitlement-gate"]
    codes = {
        blocker["code"]
        for order_result in entitlement["orders"]
        for blocker in order_result["blockers"]
    }
    assert "PHASED_CUSTOMER_NOT_ADMITTED" in codes
    assert "CONTINUOUS_WINDOW_REQUIRES_RESERVED" in codes

    print("SELF-CHECKS PASSED: normal dependency, missing edge, resource conflict,")
    print("reserved no-lending, carrier/station timelines and entitlement gates.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path, default=ROOT / "desk_scenario.json")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("verify", help="verify snapshots and semantic data gates")

    plan = sub.add_parser("plan", help="plan one case or all cases")
    plan.add_argument("--case")
    plan.add_argument("--json", action="store_true", help="print machine-readable JSON")

    run = sub.add_parser("run", help="plan, execute simulation receipts and write run JSON")
    run.add_argument("--case")
    run.add_argument("--out", type=Path, default=ROOT / "cases" / "runs" / "desk-run.json")

    query = sub.add_parser("query", help="query one order's step and gate status")
    query.add_argument("--run", type=Path, default=ROOT / "cases" / "runs" / "desk-run.json")
    query.add_argument("--case", required=True)
    query.add_argument("--order", required=True)

    sub.add_parser("demo", help="run all narrative cases, self-checks and write run JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "verify":
        scenario = load_json(args.scenario)
        scenario["_base_dir"] = str(args.scenario.resolve().parent)
        evidence = verify_evidence(scenario)
        print(canonical(evidence), )
        return 0

    if args.command in {"plan", "run", "demo"}:
        case_id = getattr(args, "case", None)
        run = run_scenario(args.scenario, case_id)
        if args.command == "plan":
            if args.json:
                print(json.dumps(run, ensure_ascii=False, indent=2))
            else:
                print_demo_report(run)
            return 0

        if args.command == "run":
            write_run(run, args.out)
            print(f"Wrote simulation run with receipts: {args.out}")
            print_demo_report(run)
            return 0

        # demo
        out = ROOT / "cases" / "runs" / "desk-run.json"
        write_run(run, out)
        print_demo_report(run)
        self_checks(run)
        print(f"\nRun receipts written to {out}")
        return 0

    if args.command == "query":
        return query_run(args.run, args.case, args.order)

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
