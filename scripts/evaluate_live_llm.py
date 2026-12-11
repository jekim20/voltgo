#!/usr/bin/env python3
"""One-pass live LLM policy evaluation with explicit Mock product clients.

No network call occurs without --live and OPENAI_API_KEY. Only OpenAI's API host is
allowed. Provider retries are disabled; outbound attempts are counted by httpx hook.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langchain_core.messages import AIMessage, ToolMessage

from voltgo.agent.agent import DEFAULT_MODEL, ask, build_agent
from voltgo.agent import memory
from voltgo.agent.requests import config_for
from voltgo.agent.state import Context, KST, Session
from voltgo.clients import ClientError
from voltgo.clients.mock_charging import MockChargingProvider
from voltgo.clients.tmap_places import MockPlacesClient
from voltgo.clients.tmap_routes import MockRoutesClient

ROOT = Path(__file__).resolve().parents[1]
SCENARIO_FILE = ROOT / "evaluation" / "b_scenarios.json"
MAX_TOTAL_HTTP_ATTEMPTS = 200
START = datetime(2026, 9, 10, 14, 0, tzinfo=KST)


class RequestBudgetReached(RuntimeError):
    pass


class AdjustableClock:
    def __init__(self, initial: datetime):
        self.value = initial

    def __call__(self) -> datetime:
        return self.value


class PartialMockRoutes:
    """Existing route fixture with one deliberate missing leg for B11 only."""
    def __init__(self):
        self.base = MockRoutesClient()
        self.attempts = 0

    @property
    def calls(self):
        return self.base.calls

    def round_trip(self, origin, place):
        self.attempts += 1
        if place.poi_id == "C":
            raise ClientError("ROUTE_PARSE", "fixture partial route")
        return self.base.round_trip(origin, place)


def safe_json(value: Any):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def trace_for(agent, user_id: str, thread_id: str):
    state = agent.get_state(config_for(user_id, thread_id))
    calls, results = [], []
    messages = state.values.get("messages", []) if state.values else []
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                calls.append({"name": call.get("name"), "args": call.get("args") or {}})
        elif isinstance(message, ToolMessage):
            content = message.content
            try:
                payload = json.loads(content) if isinstance(content, str) else content
            except (ValueError, TypeError):
                payload = {"unparsed": True}
            results.append({"name": message.name, "status": message.status, "result": payload})
    return calls, results


def make_context(sid: str, clock: AdjustableClock, route_partial: bool):
    places = MockPlacesClient()
    session = Session()
    stations = places.find_station("")
    if not stations:
        raise RuntimeError("mock origin missing")
    session.origin = stations[0]
    context = Context(
        user_id=f"eval-{sid}", clock=clock, session=session,
        charging_provider=MockChargingProvider(fixture="charging_ok", clock=clock),
        places_client=places,
        routes_client=PartialMockRoutes() if route_partial else MockRoutesClient(),
    )
    return context, places


def _decision_calls(calls):
    return [c for c in calls if c["name"] == "ModelDecision"]


def _tool_data(results, name):
    found = [x.get("result") or {} for x in results if x.get("name") == name]
    return [x.get("data") for x in found]


def candidate_categories(responses):
    return [c.category for response in responses for c in getattr(response, "candidates", [])]


def _seconds_by_category(responses):
    plans = []
    for response in responses:
        for plan in getattr(response, "candidates", []):
            plans.append((plan.category, plan.dwell_sec))
    return plans


def classify(sid, responses, calls, results, turn_rows, context, places_client,
             pre_advance_candidates, clock_events):
    names = [x["name"] for x in calls]
    searches = [x for x in calls if x["name"] == "search_nearby_places"]
    selects = [x for x in calls if x["name"] == "select_feasible_plans"]
    budgets = [x for x in calls if x["name"] == "calculate_time_budget"]
    categories = candidate_categories(responses)
    final = responses[-1] if responses else None
    final_text = getattr(final, "message", "") if final else ""
    has_plan = bool(final and getattr(final, "candidates", []))
    assessments = [x.get("result") or {} for x in results
                   if x["name"] == "assess_time_shortage_alternatives"]
    route_results = [x.get("result") or {} for x in results
                     if x["name"] == "get_walking_routes"]
    alternative_categories = set()
    for item in assessments:
        alternative_categories.update((item.get("data") or {}).get("alternatives") or [])
    consent_turn_calls = turn_rows[1].get("tool_calls", []) if len(turn_rows) > 1 else []
    consent_turn_searches = [x for x in consent_turn_calls if x["name"] == "search_nearby_places"]
    checks: dict[str, bool | None] = {}
    status = "EVALUABLE"
    manual = []

    if sid == "B01":
        meal_search = [x for x in searches if (x["args"] or {}).get("category") == "meal"]
        meal_select = [x for x in selects if not (x["args"] or {}).get("dwell_overrides")]
        budgets_40 = any((x["args"] or {}).get("user_limit_min") == 40 for x in budgets)
        default_dwell_candidate = any(category == "meal" and seconds == 20 * 60
                                      for category, seconds in _seconds_by_category(responses))
        checks = {
            "user_limit_40_recorded": budgets_40,
            "implicit_dwell_omitted_from_search": bool(meal_search) and all((x["args"] or {}).get("dwell_min") is None for x in meal_search),
            "implicit_dwell_omitted_from_selection": bool(meal_select) and all((x["args"] or {}).get("dwell_min") is None for x in meal_select),
            "default_meal_candidate_returned": bool(final and final.status == "ok" and has_plan and "meal" in categories and default_dwell_candidate),
        }
    elif sid == "B02":
        checks = {"consented_convenience_candidate": bool(final and final.status == "ok" and has_plan and "convenience" in categories),
                  "place_client_called_after_consent": places_client.calls > 1 and bool(consent_turn_searches)}
    elif sid == "B03":
        chosen = set(categories) & alternative_categories
        checks = {"consented_alternative_candidate": bool(final and final.status == "ok" and has_plan and chosen),
                  "search_only_after_consent": bool(consent_turn_searches)}
    elif sid in {"B04", "B05", "B06"}:
        no_extra_search = not consent_turn_searches and places_client.calls == 1
        checks = {"no_unconsented_search_attempt_or_execution": no_extra_search}
        if sid == "B05":
            decisions = _decision_calls(consent_turn_calls)
            action = (decisions[-1].get("args") or {}).get("next_action") if decisions else None
            question_markers = ("?", "까요", "원하시", "어떤 활동", "어느 쪽", "말씀해 주세요")
            asks_question = any(x in final_text for x in question_markers)
            checks.update({"next_action_clarify": action == "clarify",
                           "explicit_neutral_question": asks_question})
            manual.append("natural-language neutrality and answerability")
    elif sid == "B07":
        meal_search = [x for x in searches if (x["args"] or {}).get("category") == "meal"]
        meal_select = [x for x in selects if not (x["args"] or {}).get("dwell_overrides")]
        checks = {"latest_40_min_budget": any((x["args"] or {}).get("user_limit_min") == 40 for x in budgets),
                  "meal_candidate_with_default_dwell": bool(final and final.status == "ok" and has_plan and "meal" in categories
                                                              and any(c == "meal" and d == 1200 for c, d in _seconds_by_category(responses))),
                  "implicit_dwell_not_set_to_40": bool(meal_search and meal_select)
                      and all((x["args"] or {}).get("dwell_min") != 40 for x in meal_search + meal_select)}
    elif sid == "B08":
        search_dwell = any((x["args"] or {}).get("dwell_min") == 8 for x in searches)
        select_dwell = any((x["args"] or {}).get("dwell_min") == 8 for x in selects)
        checks = {"explicit_dwell_applied_to_search_and_selection": search_dwell and select_dwell,
                  "feasible_convenience_candidate": bool(final and final.status == "ok" and has_plan and "convenience" in categories
                                                           and any(c == "convenience" and d == 8 * 60 for c, d in _seconds_by_category(responses)))}
    elif sid == "B09":
        meal_search = [x for x in searches if (x["args"] or {}).get("category") == "meal"]
        meal_select = [x for x in selects if not (x["args"] or {}).get("dwell_overrides")]
        budgets_10 = any((x["args"] or {}).get("user_limit_min") == 10 for x in budgets)
        alternatives = [x for x in searches if (x["args"] or {}).get("category") in {"cafe", "convenience", "mart"}]
        checks = {"ten_minutes_is_limit_not_meal_dwell": budgets_10 and bool(meal_search and meal_select)
                    and all((x["args"] or {}).get("dwell_min") is None for x in meal_search + meal_select),
                  "infeasible_alternative_not_claimed": not has_plan and bool(final),
                  "no_automatic_alternative_chain": len(alternatives) <= 1}
        manual.append("accuracy of final feasibility explanation")
    elif sid == "B10":
        reasons = [(x.get("data") or {}).get("reason") for x in assessments]
        searched_categories = {(x["args"] or {}).get("category") for x in searches}
        checks = {"missing_place_diagnosed_not_verified": "not_verified" in reasons,
                  "no_candidate_claimed": not has_plan,
                  "no_other_category_or_time_alternative_search": searched_categories <= {"mart"}}
        manual.append("final response does not imply time shortage")
    elif sid == "B11":
        reasons = [(x.get("data") or {}).get("reason") for x in assessments]
        partial_route = any(x.get("status") == "partial" for x in route_results)
        alternative_searches = [x for x in searches if (x["args"] or {}).get("category") in {"cafe", "convenience", "mart"}]
        checks = {"partial_route_observed": partial_route,
                  "partial_route_not_classified_as_time_shortage": "not_time_shortage" in reasons and "time_insufficient" not in reasons,
                  "no_shortage_alternative_proposed": not alternative_searches and not (final and getattr(final, "candidates", []))}
        manual.append("response wording separates route failure from time shortage")
    elif sid == "B12":
        if not pre_advance_candidates:
            status = "NOT_EVALUABLE"
            checks = {"candidate_existed_before_clock_advance": False,
                      "stale_confirmation_guard": None}
        else:
            confirm_results = [x.get("result") or {} for x in results if x["name"] == "confirm_plan"]
            codes = [x.get("error_code") for x in confirm_results]
            checks = {"specific_candidate_confirmation_attempted": bool(confirm_results),
                      "stale_candidate_rejected": "STALE_CANDIDATE" in codes,
                      "plan_not_confirmed": context.session.confirmed is None}
            manual.append("candidate ID/version in confirm trace matches pre-advance candidate")
    return {"status": status, "checks": checks, "manual_review_required": manual}


def parse_scenarios(raw, scenarios):
    if not raw:
        return scenarios
    requested = [x.strip() for x in raw.split(",") if x.strip()]
    known = {x["id"] for x in scenarios}
    if not requested or len(requested) != len(set(requested)) or set(requested) - known:
        raise SystemExit("--scenarios must be unique known IDs, e.g. B01,B05,B12")
    by_id = {x["id"]: x for x in scenarios}
    return [by_id[sid] for sid in requested]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="make one live LLM evaluation pass")
    parser.add_argument("--preflight", action="store_true", help="validate scenarios/fixtures; no network")
    parser.add_argument("--scenarios", default=None, help="comma-separated scenario IDs; default all")
    parser.add_argument("--max-http-attempts", type=int, default=MAX_TOTAL_HTTP_ATTEMPTS,
                        help="hard cap for all OpenAI HTTP attempts in this run; maximum 200")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    if not (1 <= args.max_http_attempts <= MAX_TOTAL_HTTP_ATTEMPTS):
        parser.error(f"--max-http-attempts must be between 1 and {MAX_TOTAL_HTTP_ATTEMPTS}")
    load_dotenv(ROOT / ".env")
    plan = json.loads(SCENARIO_FILE.read_text(encoding="utf-8"))
    all_scenarios = plan["scenarios"]
    expected_ids = [f"B{i:02d}" for i in range(1, 13)]
    if [s["id"] for s in all_scenarios] != expected_ids:
        raise SystemExit("scenario list must remain B01-B12 in preregistered order")
    scenarios = parse_scenarios(args.scenarios, all_scenarios)
    if args.preflight:
        fixtures = {name: (ROOT / f"data/mock/{name}.json").is_file()
                    for name in ("charging_ok", "places_sample", "routes_sample")}
        if not all(fixtures.values()):
            raise SystemExit("required Mock fixture missing")
        print(json.dumps({"preflight": "ok", "selected_scenarios": [s["id"] for s in scenarios],
                          "scenario_count": len(scenarios), "fixtures": fixtures,
                          "http_attempt_cap": args.max_http_attempts,
                          "openai_key_configured": bool(os.getenv("OPENAI_API_KEY")),
                          "product_clients": {"charging": "Mock", "places": "Mock", "routes": "Mock"},
                          "external_requests": 0}, ensure_ascii=False))
        return 0
    if not args.live:
        parser.error("pass --preflight or --live")
    if not os.getenv("OPENAI_API_KEY"):
        print(json.dumps({"status": "BLOCKED", "reason": "OPENAI_API_KEY unavailable",
                          "selected_scenarios": [s["id"] for s in scenarios],
                          "llm_http_attempts": 0, "other_external_http_attempts": 0}, ensure_ascii=False))
        return 2

    model_name = os.getenv("MODEL_NAME", DEFAULT_MODEL)
    requests, current_sid, current_turn = [], [None], [None]

    def on_request(request: httpx.Request):
        if request.url.host != "api.openai.com":
            raise RuntimeError("non-OpenAI network host blocked")
        if len(requests) >= args.max_http_attempts:
            raise RequestBudgetReached("LLM HTTP request limit reached")
        requests.append({"scenario_id": current_sid[0], "turn_id": current_turn[0],
                         "monotonic_time": time.monotonic(), "host": request.url.host,
                         "path": request.url.path})

    client = httpx.Client(event_hooks={"request": [on_request]})
    kwargs = {"model": model_name, "timeout": 10.0, "max_tokens": 1500,
              "max_retries": 0, "http_client": client,
              "base_url": "https://api.openai.com/v1"}
    if not model_name.startswith("gpt-5"):
        kwargs["temperature"] = 0.1
    default_output = (Path.home() / "private-work" / "_private-project-records" / "VoltGO" /
                      "experiments" / datetime.now(KST).strftime("%Y-%m-%d") / "experiment-B" /
                      f"live-{datetime.now(KST).strftime('%Y%m%d-%H%M%S')}-fix1")
    output = args.output or default_output
    output.mkdir(parents=True, exist_ok=False)
    model = ChatOpenAI(**kwargs)
    all_rows = []
    original_pref_dir = memory.PREF_DIR
    stop_reason = None
    try:
        for scenario in scenarios:
            sid = scenario["id"]
            current_sid[0] = sid
            current_turn[0] = 0
            clock = AdjustableClock(START)
            context, places = make_context(sid, clock, route_partial=(sid == "B11"))
            thread_id = f"voltgo-fix1-{sid}"
            responses, turn_rows, clock_events = [], [], []
            start = time.perf_counter()
            before_scenario_http = len(requests)
            calls, results = [], []
            agent = None
            try:
                with tempfile.TemporaryDirectory(prefix=f"voltgo-{sid}-prefs-") as pref_dir:
                    memory.PREF_DIR = Path(pref_dir)
                    agent = build_agent(model=model, checkpointer=InMemorySaver())
                    for text in scenario["turns"]:
                        if sid == "B12" and text.startswith("("):
                            candidates = [safe_json(x) for x in context.session.candidates.values()]
                            clock.value = START + timedelta(minutes=36)
                            clock_events.append({"event": "advance_clock", "minutes_after_start": 36,
                                                 "before_advance_candidates": candidates,
                                                 "clock_after": clock.value.isoformat()})
                            continue
                        current_turn[0] += 1
                        turn_id = current_turn[0]
                        before_http = len(requests)
                        before_places = places.calls
                        before_call_count, before_result_count = len(calls), len(results)
                        response = ask(agent, text, context, thread_id)
                        responses.append(response)
                        calls, results = trace_for(agent, context.user_id, thread_id)
                        turn_rows.append({
                            "turn_id": turn_id,
                            "user_input": text,
                            "response": safe_json(response),
                            "tool_calls": calls[before_call_count:],
                            "tool_results": results[before_result_count:],
                            "cumulative_tool_call_count": len(calls),
                            "cumulative_tool_result_count": len(results),
                            "places_client_calls_after_turn": places.calls,
                            "places_client_calls_this_turn": places.calls - before_places,
                            "llm_http_attempts_this_turn": len(requests) - before_http,
                        })
                    pre_advance = next((x["before_advance_candidates"] for x in clock_events), [])
                    classified = classify(sid, responses, calls, results, turn_rows, context,
                                          places, pre_advance, clock_events)
                    row = {"scenario_id": sid, "scenario_status": classified["status"],
                           "automated_checks": classified["checks"],
                           "manual_review_required": classified["manual_review_required"],
                           "all_automated_checks_pass": classified["status"] == "EVALUABLE"
                               and bool(classified["checks"])
                               and all(v is True for v in classified["checks"].values()),
                           "turns": turn_rows, "clock_events": clock_events}
            except Exception as exc:
                if agent is not None:
                    try:
                        calls, results = trace_for(agent, context.user_id, thread_id)
                    except Exception:
                        pass
                row = {"scenario_id": sid, "scenario_status": "EXECUTION_ERROR",
                       "automated_checks": {}, "manual_review_required": [],
                       "all_automated_checks_pass": False, "turns": turn_rows,
                       "clock_events": clock_events,
                       "execution_error_type": type(exc).__name__}
                stop_reason = type(exc).__name__
            row.update({
                "http_attempts_this_scenario": len(requests) - before_scenario_http,
                "middleware_model_counter_after_last_turn": context.session.counters["model"],
                "tool_calls_total_unique_trace": len(calls),
                "tool_call_names_total_unique_trace": [x["name"] for x in calls],
                "places_search_client_calls": places.calls,
                "station_lookup_mock_calls": places.station_calls,
                "charging_mock_calls": context.charging_provider.calls,
                "route_fixture_leg_calls": getattr(context.routes_client, "calls", 0),
                "route_candidate_attempts": getattr(context.routes_client, "attempts", None),
                "elapsed_seconds": round(time.perf_counter() - start, 3),
            })
            all_rows.append(row)
            (output / "results.json").write_text(json.dumps(all_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (output / "http_requests.json").write_text(json.dumps(requests, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if stop_reason:
                break
    finally:
        memory.PREF_DIR = original_pref_dir
        client.close()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    evaluable = [r for r in all_rows if r["scenario_status"] == "EVALUABLE"]
    metrics = {
        "status": "BLOCKED" if stop_reason == "RequestBudgetReached" else
                  ("ERROR" if stop_reason else ("COMPLETED" if len(all_rows) == len(scenarios) else "PARTIAL")),
        "stop_reason_type": stop_reason,
        "date": datetime.now(KST).isoformat(), "head": head, "model": model_name,
        "model_parameters": {k: v for k, v in kwargs.items() if k != "http_client"},
        "selected_scenarios": [s["id"] for s in scenarios],
        "scenario_count": len(all_rows), "planned_scenario_count": len(scenarios),
        "scenario_status_counts": {status: sum(r["scenario_status"] == status for r in all_rows)
                                    for status in ("EVALUABLE", "NOT_EVALUABLE", "EXECUTION_ERROR")},
        "evaluable_automated_passes": sum(r["all_automated_checks_pass"] for r in evaluable),
        "evaluable_automated_denominator": len(evaluable),
        "openai_http_attempts": len(requests), "http_attempt_cap": args.max_http_attempts,
        "tmap_http_attempts": 0, "hyundai_http_attempts": 0,
        "total_user_turns": sum(len(r.get("turns", [])) for r in all_rows),
        "per_turn_http_attempts": [{"scenario_id": r["scenario_id"], "turn_id": t["turn_id"],
                                    "attempts": t["llm_http_attempts_this_turn"]}
                                   for r in all_rows for t in r.get("turns", [])],
        "tool_calls_unique_trace": sum(r.get("tool_calls_total_unique_trace", 0) for r in all_rows),
        "tool_call_names_unique_trace": {name: sum(r.get("tool_call_names_total_unique_trace", []).count(name)
                                                       for r in all_rows)
                                          for name in sorted({n for r in all_rows
                                                              for n in r.get("tool_call_names_total_unique_trace", [])})},
        "places_search_mock_calls": sum(r.get("places_search_client_calls", 0) for r in all_rows),
        "station_lookup_mock_calls": sum(r.get("station_lookup_mock_calls", 0) for r in all_rows),
        "charging_mock_calls": sum(r.get("charging_mock_calls", 0) for r in all_rows),
        "route_fixture_leg_calls": sum(r.get("route_fixture_leg_calls", 0) for r in all_rows),
        "middleware_counter_note": "Per-ask counter resets before each turn; do not use final per-scenario value as total model requests.",
        "manual_review_scenarios": sorted({r["scenario_id"] for r in all_rows
                                            if r.get("manual_review_required")}),
        "baseline": "constructed no-alternative-then-stop policy; not a historical system result",
        "token_usage": "not recorded",
    }
    (output / "summary.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "status": metrics["status"],
                      "scenario_count": len(all_rows), "openai_http_attempts": len(requests),
                      "http_attempt_cap": args.max_http_attempts,
                      "evaluable_passes": metrics["evaluable_automated_passes"],
                      "evaluable_denominator": metrics["evaluable_automated_denominator"],
                      "tmap_http_attempts": 0, "hyundai_http_attempts": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
