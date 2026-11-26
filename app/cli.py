"""Command line for the platform's REST API: python -m app.cli --help

AIPTS_URL (default http://localhost:8000) and AIPTS_API_KEY (or API_KEY) say where and how to connect.
"""
import argparse
import getpass
import json
import os
import sys

import httpx


class CliError(Exception):
    pass


def call(http: httpx.Client, method: str, path: str, body: dict | None = None):
    try:
        r = http.request(method, path, json=body)
    except httpx.HTTPError as e:
        raise CliError(f"cannot reach {http.base_url}: {e}") from e
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise CliError(f"{r.status_code} {detail}")
    return r.json() if "json" in r.headers.get("content-type", "") else r.text


def _plan_line(spec: dict) -> str:
    stages = " -> ".join(f"{s['target_tps']}tps{'~' if s.get('ramp') else ''} x {s['duration_seconds']}s" for s in spec["stages"])
    what = ("scenario " + " > ".join(s["name"] for s in spec["steps"])) if spec.get("steps") else f"{spec['method']} {spec['path']}"
    return f"{what} | {stages}" + (" | open model" if spec.get("model") == "open" else "")


def format_runs(runs: list[dict]) -> str:
    if not runs:
        return "no runs"
    w = max(len(r["id"]) for r in runs)
    return "\n".join(f"{r['id']:<{w}}  {r['status']:<22} {r['service'] or '-':<14} {r['jira_issue'] or '-':<10} "
                     f"{(r['error'] or '')[:60]}" for r in runs)


def format_run(run: dict) -> str:
    out = [f"{run['id']}: {run['status']}  ({run['service'] or '-'} / {run['environment'] or '-'}, Jira {run['jira_issue'] or '-'})"]
    if run.get("error"):
        out.append(f"  error: {run['error']}")
    if run.get("spec"):
        out.append(f"  plan: {_plan_line(run['spec'])}")
        sla = run["spec"]["sla"]
        out.append(f"  sla: p95 <= {sla['p95_ms']} ms" + (f", p99 <= {sla['p99_ms']} ms" if sla.get("p99_ms") else "")
                   + (f", errors <= {sla['error_rate']:.1%}" if sla.get("error_rate") is not None else ""))
    for r in run.get("review") or []:
        out.append(f"  [{r['severity']}] {r['message']}")
    if run.get("result"):
        res = run["result"]
        out.append(f"  result: {'PASSED' if res['sla']['passed'] else 'FAILED'} | p95 {res['p95_ms']:g} ms | "
                   f"{res['rps']:.1f} rps | {res['requests']} requests, {res['failures']} failures")
        for f in res.get("findings") or []:
            out.append(f"  finding [{f['severity']}] {f['title']}")
    return "\n".join(out)


def main(argv=None, http: httpx.Client | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aipts", description="Drive the AI performance testing platform.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    runs = sub.add_parser("runs", help="list runs, newest first")
    runs.add_argument("--status")
    runs.add_argument("--limit", type=int, default=20)
    for name, hlp in (("show", "plan, review, result and error of a run"), ("report", "the Markdown report"),
                      ("results", "raw results JSON"), ("audit", "who did what, when")):
        sub.add_parser(name, help=hlp).add_argument("run_id")
    for name, hlp in (("approve-plan", "approve the plan"), ("approve-execution", "approve running it"),
                      ("start", "start the approved test"), ("cancel", "cancel (also stops a running test)"),
                      ("reject", "reject the plan"),
                      ("replan", "plan again from the current Jira issue text"), ("set-baseline", "make this passed run the baseline")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("run_id")
        p.add_argument("--by", default=getpass.getuser(), help="who is doing this (recorded in the audit log)")
    stop = sub.add_parser("stop-all", help="emergency stop: cancel every running test")
    stop.add_argument("--by", default=getpass.getuser())
    sub.add_parser("jobs", help="queue health")
    sub.add_parser("targets", help="services a test may hit and their limits")
    args = ap.parse_args(argv)

    http = http or httpx.Client(base_url=os.getenv("AIPTS_URL", "http://localhost:8000"), timeout=30,
                                headers={"X-API-Key": os.getenv("AIPTS_API_KEY") or os.getenv("API_KEY", "")})
    base = "/api/v1/test-runs"
    try:
        if args.cmd == "runs":
            q = f"?limit={args.limit}" + (f"&status={args.status}" if args.status else "")
            print(format_runs(call(http, "GET", base + q)))
        elif args.cmd == "show":
            print(format_run(call(http, "GET", f"{base}/{args.run_id}")))
        elif args.cmd == "report":
            print(call(http, "GET", f"{base}/{args.run_id}/report"))
        elif args.cmd in ("results", "audit", "jobs", "targets"):
            path = {"jobs": "/api/v1/jobs", "targets": "/api/v1/targets"}.get(args.cmd) or f"{base}/{args.run_id}/{args.cmd}"
            print(json.dumps(call(http, "GET", path), indent=2, default=str))
        elif args.cmd == "stop-all":
            print("stopped:", ", ".join(call(http, "POST", f"{base}/stop-all", {"approved_by": args.by})["stopped"]) or "nothing was running")
        elif args.cmd == "set-baseline":
            print(json.dumps(call(http, "POST", f"{base}/{args.run_id}/set-baseline", {"approved_by": args.by}), indent=2))
        else:
            print(format_run(call(http, "POST", f"{base}/{args.run_id}/{args.cmd}", {"approved_by": args.by})))
    except CliError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
