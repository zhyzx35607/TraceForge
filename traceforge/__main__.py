import argparse
import sys


def _configure_utf8_stdio() -> None:
    """Keep JSON diagnostics printable on Windows consoles and CI runners."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main(argv=None):
    _configure_utf8_stdio()
    argv = list(argv) if argv is not None else sys.argv[1:]
    if argv and argv[0] == "join":
        from .trace_join import main as join_main
        return join_main(argv[1:])
    if argv and argv[0] == "compare":
        from .trace_compare.cli import main as compare_main
        return compare_main(argv[1:])
    if argv and argv[0] == "ingest":
        from .ingest.otlp import main as ingest_main
    elif argv and argv[0] == "otlp-ingest":
        from .otlp_ingest.cli import main as ingest_main
        return ingest_main(argv[1:])
    parser = argparse.ArgumentParser(prog="traceforge")
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="Start the local workbench")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8710)
    commands.add_parser("evaluate", help="Run reproducible offline harness evaluation")
    commands.add_parser("retrieval-evaluate", help="Compare lexical retrieval methods on the public synthetic corpus")
    doctor = commands.add_parser("doctor", help="Inspect dependencies and provider connectivity")
    doctor.add_argument("--smoke", action="store_true", help="Also make one small billed generation request")
    benchmark = commands.add_parser("benchmark", help="Run the isolated multi-fault benchmark")
    benchmark.add_argument("--mode", choices=["oracle", "retrieval", "live"], default="oracle")
    benchmark.add_argument("--case", action="append", dest="cases", help="Case ID; repeat to select several")
    incidents = commands.add_parser("incidents-verify", help="Verify generated multilingual incidents offline")
    incidents.add_argument("--report", default="docs/benchmark-60.md")
    from .incident_report.cli import add_parser as add_incident_report_parser
    add_incident_report_parser(commands)
    profile = commands.add_parser("profile", help="Analyze a Chrome Trace Event JSON file")
    profile.add_argument("trace", help="Path to trace JSON")
    profile.add_argument("--format", choices=["json", "text"], default="text")
    commands.add_parser("join", help="Join bounded JSONL span streams by correlation keys")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        import asyncio
        import json

        from .config import Settings
        from .diagnostics import doctor
        print(json.dumps(asyncio.run(doctor(Settings.from_env(), smoke=args.smoke)), ensure_ascii=False, indent=2))
        return 0
    if args.command == "incident-report":
        from .incident_report.cli import write_report
        return write_report(args.trace, args.out, args.slow_ms)
    if args.command == "evaluate":
        from .evaluation import main as evaluate
        return evaluate()
    if args.command == "retrieval-evaluate":
        import json

        from .config import Settings
        from .retrieval_evaluation import run_retrieval_evaluation
        report = run_retrieval_evaluation(Settings.from_env())
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "incidents-verify":
        import json
        from pathlib import Path

        from .incident_benchmark import markdown_report, run_offline_benchmark
        report = run_offline_benchmark()
        Path(args.report).write_text(markdown_report(report), encoding="utf-8")
        summary = {key: value for key, value in report.items() if key != "results"}
        if report["status"] != "completed":
            failures = [
                {key: result.get(key) for key in
                 ("id", "language", "error", "baseline_exit", "patched_exit", "tamper_blocked")}
                for result in report["results"] if not result["passed"]
            ]
            summary["failures"] = failures
            for failure in failures:
                detail = (failure.get("error") or
                          f"baseline={failure.get('baseline_exit')} patched={failure.get('patched_exit')} "
                          f"tamper_blocked={failure.get('tamper_blocked')}")
                print(f"::warning title=multilingual replay {failure['id']}::{detail}")
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if report["status"] == "completed" else 1
    if args.command == "benchmark":
        import asyncio
        import json

        from .benchmark import run_benchmark
        from .config import Settings
        report = asyncio.run(run_benchmark(Settings.from_env(), args.mode, args.cases))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["status"] == "completed" and not report["metrics"]["failed_cases"] else 1
    if args.command == "profile":
        import json

        from .profile import report as profile_report
        result = profile_report(args.trace)
        if args.format == "json":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"Critical path: {result['critical_path_duration_us']:g} us")
            print("Path: " + " -> ".join(result["critical_path"]))
            print("Self time by component:")
            for component, duration in result["self_time_us"].items():
                print(f"  {component}: {duration:g} us")
            for diagnostic in result["diagnostics"]:
                print(f"Diagnostic: {diagnostic}")
        return 0
    if args.command in {None, "serve"}:
        import uvicorn

        from .api import create_app
        from .config import Settings
        settings = Settings.from_env()
        host = getattr(args, "host", "127.0.0.1")
        if host not in {"127.0.0.1", "localhost", "::1"} and not settings.api_token:
            parser.error("非本机监听必须设置 TRACEFORGE_API_TOKEN")
        uvicorn.run(create_app(settings), host=host, port=getattr(args, "port", 8710))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
